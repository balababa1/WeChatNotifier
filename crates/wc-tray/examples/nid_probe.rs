//! 临时诊断用 example：对比 windows-rs 封装与原生 GetProcAddress 调用的 Shell_NotifyIconW。
//! 只在开发期使用，不进最终产物。

use std::ffi::c_void;

use windows::core::PCWSTR;
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, WPARAM};
use windows::Win32::System::LibraryLoader::{GetModuleHandleW, GetProcAddress, LoadLibraryW};
use windows::Win32::UI::Shell::{
    Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE, NIF_TIP, NIM_ADD, NIM_DELETE, NOTIFYICONDATAW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, LoadIconW, RegisterClassExW, HICON,
    IDI_APPLICATION, WINDOW_EX_STYLE, WINDOW_STYLE, WNDCLASSEXW,
};

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    unsafe { DefWindowProcW(hwnd, msg, wp, lp) }
}

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

fn main() {
    println!("size_of::<NOTIFYICONDATAW>() = {}", std::mem::size_of::<NOTIFYICONDATAW>());
    println!("size_of::<HICON>() = {}", std::mem::size_of::<HICON>());
    println!("offset cbSize   = {}", std::mem::offset_of!(NOTIFYICONDATAW, cbSize));
    println!("offset hWnd     = {}", std::mem::offset_of!(NOTIFYICONDATAW, hWnd));
    println!("offset uID      = {}", std::mem::offset_of!(NOTIFYICONDATAW, uID));
    println!("offset uFlags   = {}", std::mem::offset_of!(NOTIFYICONDATAW, uFlags));
    println!("offset uCallback= {}", std::mem::offset_of!(NOTIFYICONDATAW, uCallbackMessage));
    println!("offset hIcon    = {}", std::mem::offset_of!(NOTIFYICONDATAW, hIcon));
    println!("offset szTip    = {}", std::mem::offset_of!(NOTIFYICONDATAW, szTip));
    println!("offset dwState  = {}", std::mem::offset_of!(NOTIFYICONDATAW, dwState));
    println!("offset szInfo   = {}", std::mem::offset_of!(NOTIFYICONDATAW, szInfo));
    println!("offset szInfoTtl= {}", std::mem::offset_of!(NOTIFYICONDATAW, szInfoTitle));

    let class_name = wide("NidProbeWnd");
    let title = wide("nid_probe");
    let hinst = unsafe { GetModuleHandleW(None) }.unwrap_or_default();
    let wc = WNDCLASSEXW {
        cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
        lpfnWndProc: Some(wndproc),
        hInstance: hinst.into(),
        lpszClassName: PCWSTR(class_name.as_ptr()),
        ..Default::default()
    };
    unsafe { RegisterClassExW(&wc) };

    let hwnd = unsafe {
        CreateWindowExW(
            WINDOW_EX_STYLE(0),
            PCWSTR(class_name.as_ptr()),
            PCWSTR(title.as_ptr()),
            WINDOW_STYLE(0),
            0,
            0,
            0,
            0,
            None,
            None,
            Some(hinst.into()),
            None,
        )
    }
    .expect("CreateWindowExW");
    println!("hwnd = {:?}", hwnd);

    let hicon = match unsafe { LoadIconW(None, IDI_APPLICATION) } {
        Ok(h) => h,
        Err(e) => {
            println!("LoadIconW 失败: {e}");
            return;
        }
    };
    println!("hicon = {:?}", hicon.0);

    let mut tooltip = [0u16; 128];
    for (i, c) in "WeChatNotifier".encode_utf16().enumerate() {
        tooltip[i] = c;
    }

    // 对照 1：系统图标
    // 对照 2：从 ico 文件加载（托盘程序实际使用的路径）
    let ico_path = wide("data\\wechat_new.ico");
    let file_icon = unsafe {
        windows::Win32::UI::WindowsAndMessaging::LoadImageW(
            None,
            PCWSTR(ico_path.as_ptr()),
            windows::Win32::UI::WindowsAndMessaging::IMAGE_ICON,
            16,
            16,
            windows::Win32::UI::WindowsAndMessaging::LR_LOADFROMFILE,
        )
    };
    let file_icon_h: HICON = match &file_icon {
        Ok(h) => HICON(h.0),
        Err(_) => hicon,
    };
    println!("file_icon = {:?}", &file_icon);

    let candidates: [(&str, HICON); 2] = [("system", hicon), ("file", file_icon_h)];

    let mut last_nid = NOTIFYICONDATAW::default();
    for (tag, cand) in candidates {
        let nid = NOTIFYICONDATAW {
            cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: hwnd,
            uID: 1,
            uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
            uCallbackMessage: 0x0415,
            hIcon: cand,
            szTip: tooltip,
            ..Default::default()
        };
        let ok = unsafe { Shell_NotifyIconW(NIM_ADD, &nid) }.as_bool();
        println!("[wrapper][{}] hIcon={:?} NIM_ADD = {ok}", tag, cand.0);
        if ok {
            unsafe { let _ = Shell_NotifyIconW(NIM_DELETE, &nid); };
        }
        last_nid = nid;
    }
    let nid = last_nid;

    // 原生调用对照
    unsafe {
        let lib = LoadLibraryW(PCWSTR(wide("shell32.dll").as_ptr())).expect("LoadLibraryW shell32");
        let proc = match GetProcAddress(lib, windows::core::PCSTR(b"Shell_NotifyIconW\0".as_ptr())) {
            Some(p) => p,
            None => {
                println!("GetProcAddress 失败");
                return;
            }
        };
        let f: unsafe extern "system" fn(u32, *const c_void) -> i32 =
            std::mem::transmute(proc);
        let r = f(NIM_ADD.0, &nid as *const NOTIFYICONDATAW as *const c_void);
        println!("[native]  NIM_ADD = {r}");
        if r != 0 {
            let r2 = f(NIM_DELETE.0, &nid as *const NOTIFYICONDATAW as *const c_void);
            println!("[native]  NIM_DELETE = {r2}");
        }
    }

    // 子线程对照：托盘程序实际是在 spawn 出来的线程里做 NIM_ADD
    let t = std::thread::spawn(move || {
        let class_name = wide("NidProbeThreadWnd");
        let title = wide("nid_probe_thread");
        let hinst = unsafe { GetModuleHandleW(None) }.unwrap_or_default();
        let wc = WNDCLASSEXW {
            cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
            lpfnWndProc: Some(wndproc),
            hInstance: hinst.into(),
            lpszClassName: PCWSTR(class_name.as_ptr()),
            ..Default::default()
        };
        unsafe { RegisterClassExW(&wc) };
        let hwnd = match unsafe {
            CreateWindowExW(
                WINDOW_EX_STYLE(0),
                PCWSTR(class_name.as_ptr()),
                PCWSTR(title.as_ptr()),
                WINDOW_STYLE(0),
                0,
                0,
                0,
                0,
                None,
                None,
                Some(hinst.into()),
                None,
            )
        } {
            Ok(h) => h,
            Err(e) => {
                println!("[thread] CreateWindowExW 失败: {e}");
                return;
            }
        };
        let ico_path = wide("data\\wechat_new.ico");
        let hicon = match unsafe {
            windows::Win32::UI::WindowsAndMessaging::LoadImageW(
                None,
                PCWSTR(ico_path.as_ptr()),
                windows::Win32::UI::WindowsAndMessaging::IMAGE_ICON,
                16,
                16,
                windows::Win32::UI::WindowsAndMessaging::LR_LOADFROMFILE,
            )
        } {
            Ok(h) => HICON(h.0),
            Err(e) => {
                println!("[thread] LoadImageW 失败: {e}");
                return;
            }
        };
        println!("[thread] hwnd={:?} hIcon={:?}", hwnd, hicon.0);
        let nid = NOTIFYICONDATAW {
            cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: hwnd,
            uID: 1,
            uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
            uCallbackMessage: 0x0415,
            hIcon: hicon,
            szTip: tooltip,
            ..Default::default()
        };
        unsafe { windows::Win32::Foundation::SetLastError(windows::Win32::Foundation::WIN32_ERROR(0)) };
        let ok = unsafe { Shell_NotifyIconW(NIM_ADD, &nid) }.as_bool();
        let err = unsafe { windows::Win32::Foundation::GetLastError() }.0;
        println!("[thread] NIM_ADD = {ok} err={err}");
        if ok {
            unsafe { let _ = Shell_NotifyIconW(NIM_DELETE, &nid); }
        }
        // 睡一会儿，模拟托盘常驻，让图标有机会被任务栏真正落地
        std::thread::sleep(std::time::Duration::from_millis(1500));
        unsafe { let _ = DestroyWindow(hwnd); }
    });
    let _ = t.join();

    unsafe { let _ = DestroyWindow(hwnd); };
    println!("done");
}
