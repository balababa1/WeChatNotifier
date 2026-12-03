# -*- coding: utf-8 -*-
"""WinHTTP（winhttp.dll）纯 ctypes 封装，替代 urllib.request 的 HTTPS 请求。

存在的理由：整个程序只有「检查更新 / 下载安装包」两处走网络，为此在包里
背了 _ssl.pyd、_hashlib.pyd、libssl-3.dll、libcrypto-3.dll 约 5.93MB。
改用系统自带的 WinHTTP 后，这四样可以整体从包里剔除。

与 urllib 的行为差异（了解即可，均已对齐）：
  · 代理：urllib 读 WinINET（IE 设置）代理；这里读同一份注册表键
    HKCU\\...\\Internet Settings 的 ProxyEnable/ProxyServer/ProxyOverride，
    有代理就用 NAMED_PROXY，没有就用 AUTOMATIC_PROXY（走系统 WPAD），
    与 WinINET 的语义一致；
  · TLS：显式设 SECURE_PROTOCOLS = TLS1.2 | TLS1.3，不依赖系统默认值；
  · 重定向：保持 WinHTTP 默认策略（自动跟随，最多 10 跳），与 urllib 一致。
"""
import ctypes
import ctypes.wintypes as w
# v0.3.6: import time 删除（pyflakes 判定零引用）

WINHTTP_ACCESS_TYPE_DEFAULT_PROXY = 0
WINHTTP_ACCESS_TYPE_NAMED_PROXY = 3
WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY = 4

WINHTTP_FLAG_SECURE = 0x00800000
WINHTTP_QUERY_STATUS_CODE = 19
WINHTTP_QUERY_CONTENT_LENGTH = 5
WINHTTP_QUERY_FLAG_NUMBER = 0x20000000
WINHTTP_OPTION_SECURE_PROTOCOLS = 84

# TLS1.2 | TLS1.3，写死避免系统默认值过旧
SECURE_PROTOCOLS = 0x00000008 | 0x00000010

_h = ctypes.WinDLL("winhttp.dll", use_last_error=True)
_P = ctypes.c_void_p
_UL = ctypes.c_ulong
_DW = w.DWORD

_h.WinHttpOpen.argtypes = [w.LPCWSTR, _DW, w.LPCWSTR, w.LPCWSTR, _DW]
_h.WinHttpOpen.restype = _P
_h.WinHttpConnect.argtypes = [_P, w.LPCWSTR, w.WORD, _DW]
_h.WinHttpConnect.restype = _P
_h.WinHttpOpenRequest.argtypes = [_P, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR,
                                  ctypes.POINTER(w.LPCWSTR), ctypes.POINTER(w.LPCWSTR), _DW]
_h.WinHttpOpenRequest.restype = _P
_h.WinHttpSendRequest.argtypes = [_P, w.LPCWSTR, _DW, ctypes.c_void_p, _DW, _DW, ctypes.c_size_t]
_h.WinHttpSendRequest.restype = w.BOOL
_h.WinHttpReceiveResponse.argtypes = [_P, ctypes.c_void_p]
_h.WinHttpReceiveResponse.restype = w.BOOL
_h.WinHttpQueryHeaders.argtypes = [_P, _DW, w.LPCWSTR, ctypes.c_void_p,
                                   ctypes.POINTER(_DW), ctypes.POINTER(_DW)]
_h.WinHttpQueryHeaders.restype = w.BOOL
_h.WinHttpReadData.argtypes = [_P, ctypes.c_void_p, _DW, ctypes.POINTER(_DW)]
_h.WinHttpReadData.restype = w.BOOL
_h.WinHttpCloseHandle.argtypes = [_P]
_h.WinHttpCloseHandle.restype = w.BOOL
_h.WinHttpSetTimeouts.argtypes = [_P, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
_h.WinHttpSetTimeouts.restype = w.BOOL
_h.WinHttpSetOption.argtypes = [_P, _DW, ctypes.c_void_p, _DW]
_h.WinHttpSetOption.restype = w.BOOL


class WinHttpError(Exception):
    """任何一步 WinHTTP 调用失败；消息里带错误码便于对照 MSDN。"""


def _proxy_from_inet_settings():
    """读 WinINET（系统/IE 代理）配置，让 WinHTTP 的代理行为与 urllib 对齐。"""
    import winreg
    try:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
    except Exception:
        return None, None
    try:
        try:
            enabled = int(winreg.QueryValueEx(k, "ProxyEnable")[0])
        except Exception:
            enabled = 0
        if not enabled:
            return None, None
        try:
            server = str(winreg.QueryValueEx(k, "ProxyServer")[0] or "")
        except Exception:
            server = ""
        try:
            bypass = str(winreg.QueryValueEx(k, "ProxyOverride")[0] or "")
        except Exception:
            bypass = ""
    finally:
        try:
            winreg.CloseKey(k)
        except Exception:
            pass
    if not server:
        return None, None
    # ProxyServer 可能是 "host:port"，也可能是 "http=h:p;https=h:p;socks=h:p"
    pick = None
    if "=" in server:
        for part in server.split(";"):
            if "=" not in part:
                continue
            proto, val = part.split("=", 1)
            proto = proto.strip().lower()
            if proto in ("https", "http") and val.strip():
                pick = val.strip()
                if proto == "https":
                    break
    else:
        pick = server.strip()
    return (pick or None), (bypass.strip() or None)


def _split(url):
    from urllib.parse import urlsplit
    sp = urlsplit(str(url))
    if sp.scheme not in ("http", "https"):
        raise WinHttpError("不支持的协议：%s" % sp.scheme)
    host = sp.hostname or ""
    if not host:
        raise WinHttpError("URL 缺少主机名")
    port = sp.port or (443 if sp.scheme == "https" else 80)
    path = sp.path or "/"
    if sp.query:
        path += "?" + sp.query
    return sp.scheme, host, port, path


class _Stream:
    """一次 GET 的响应流，用法贴着 urllib：`with open_stream(url, ...) as resp:`。"""

    def __init__(self, url, headers=None, timeout=10.0, agent="WeChatNotifier", chunk=262144):
        self.url = str(url)
        self.chunk = int(chunk)
        self.status = 0
        self.total = 0            # Content-Length；服务端用 chunked 时为 0
        self._sess = None
        self._conn = None
        self._req = None
        self._buf = b""
        scheme, host, port, path = _split(self.url)

        proxy, bypass = _proxy_from_inet_settings()
        if proxy:
            access, proxy_w = WINHTTP_ACCESS_TYPE_NAMED_PROXY, proxy
        else:
            access, proxy_w = WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, None
        sess = _h.WinHttpOpen(agent, access, proxy_w, bypass if proxy else None, 0)
        if not sess:
            sess = _h.WinHttpOpen(agent, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, None, None, 0)
        if not sess:
            raise WinHttpError("WinHttpOpen 失败（%d）" % ctypes.get_last_error())
        self._sess = sess
        ms = max(1, int(float(timeout) * 1000))
        _h.WinHttpSetTimeouts(sess, ms, ms, ms, ms)
        try:
            proto = ctypes.c_ulong(SECURE_PROTOCOLS)
            _h.WinHttpSetOption(sess, WINHTTP_OPTION_SECURE_PROTOCOLS,
                                ctypes.byref(proto), ctypes.sizeof(proto))
        except Exception:
            pass

        conn = _h.WinHttpConnect(sess, host, port, 0)
        if not conn:
            self.close()
            raise WinHttpError("WinHttpConnect 失败（%d）" % ctypes.get_last_error())
        self._conn = conn

        flags = WINHTTP_FLAG_SECURE if scheme == "https" else 0
        req = _h.WinHttpOpenRequest(conn, "GET", path, None, None, None, flags)
        if not req:
            self.close()
            raise WinHttpError("WinHttpOpenRequest 失败（%d）" % ctypes.get_last_error())
        self._req = req

        hdr = ""
        for k, v in (headers or {}).items():
            hdr += "%s: %s\r\n" % (k, v)
        if not _h.WinHttpSendRequest(req, hdr or None, len(hdr), None, 0, 0, 0):
            err = ctypes.get_last_error()
            self.close()
            raise WinHttpError("WinHttpSendRequest 失败（%d）" % err)
        if not _h.WinHttpReceiveResponse(req, None):
            err = ctypes.get_last_error()
            self.close()
            raise WinHttpError("WinHttpReceiveResponse 失败（%d）" % err)

        code = w.DWORD(0)
        size = w.DWORD(4)
        _h.WinHttpQueryHeaders(req, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                               None, ctypes.byref(code), ctypes.byref(size), None)
        clen = w.DWORD(0)
        size2 = w.DWORD(4)
        _h.WinHttpQueryHeaders(req, WINHTTP_QUERY_CONTENT_LENGTH | WINHTTP_QUERY_FLAG_NUMBER,
                               None, ctypes.byref(clen), ctypes.byref(size2), None)
        self.status = int(code.value)
        self.total = int(clen.value)

    def _read_some(self):
        buf = ctypes.create_string_buffer(self.chunk)
        got = w.DWORD(0)
        if not _h.WinHttpReadData(self._req, buf, self.chunk, ctypes.byref(got)):
            err = ctypes.get_last_error()
            if err:
                raise WinHttpError("WinHttpReadData 失败（%d）" % err)
            return b""
        n = int(got.value)
        return buf.raw[:n] if n > 0 else b""

    def read(self, n=None):
        """读至多 n 字节（n 为 None/负数时读到结束）；EOF 返回 b""。"""
        while True:
            if n is None or n < 0:
                parts = [self._buf]
                self._buf = b""
                while True:
                    more = self._read_some()
                    if not more:
                        break
                    parts.append(more)
                return b"".join(parts)
            if len(self._buf) >= n:
                out, self._buf = self._buf[:n], self._buf[n:]
                return out
            more = self._read_some()
            if not more:
                out, self._buf = self._buf, b""
                return out
            self._buf += more

    def __iter__(self):
        while True:
            more = self._read_some()
            if not more:
                return
            yield more

    def close(self):
        for h in (self._req, self._conn, self._sess):
            if h:
                try:
                    _h.WinHttpCloseHandle(h)
                except Exception:
                    pass
        self._req = self._conn = self._sess = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def open_stream(url, headers=None, timeout=10.0, agent="WeChatNotifier", chunk=262144):
    """发起 GET 并返回响应流对象；status/total 已在构造时读好。"""
    return _Stream(url, headers=headers, timeout=timeout, agent=agent, chunk=chunk)


def http_get(url, headers=None, timeout=10.0, agent="WeChatNotifier", max_bytes=8 << 20):
    """整块取回响应正文；非 200 或超限直接抛 WinHttpError。"""
    with open_stream(url, headers=headers, timeout=timeout, agent=agent) as st:
        data = st.read()
        status = st.status
    if status != 200:
        raise WinHttpError("HTTP %d" % status)
    if max_bytes and len(data) > max_bytes:
        raise WinHttpError("响应过大（%d 字节）" % len(data))
    return data
