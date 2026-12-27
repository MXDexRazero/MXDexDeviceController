/* MXDexDeviceController WebView2 原生宿主
 * 以原生 Win32 消息循环承载 WebView2（规避 Python ctypes 回调的 SEH 冲突），
 * 通过 stdin 接收 SHOW / HIDE / RELOAD / EXIT 命令，stdout 输出状态事件。
 * 编译：cl /nologo /O2 /EHsc /I include webview_host.c /Fe:..\bin\MXDexWebViewHost.exe
 */
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <objbase.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>
#include "WebView2.h"

#define APP_MSG_BASE (WM_APP + 10)
#define APP_SHOW     (APP_MSG_BASE + 0)
#define APP_HIDE     (APP_MSG_BASE + 1)
#define APP_RELOAD   (APP_MSG_BASE + 2)
#define APP_EXIT     (APP_MSG_BASE + 3)
#define IDI_APP_ICON 101
#define TIMER_SAVE_STATE 1
#define DEFAULT_WIN_W 1680
#define DEFAULT_WIN_H 1000

typedef struct Host {
    HWND hwnd;
    ICoreWebView2Environment *env;
    ICoreWebView2Controller *ctrl;
    ICoreWebView2 *web;
    WCHAR url[2048];
    WCHAR user_data[MAX_PATH];
    WCHAR state_file[MAX_PATH];
    BOOL is_maximized;
    BOOL ready;
} Host;

static Host g_host;
static HMODULE g_loader = NULL;
static const ICoreWebView2CreateCoreWebView2ControllerCompletedHandlerVtbl CTRL_VTBL;

/* ---------- 环境创建完成回调 ---------- */
typedef struct EnvHandler {
    const ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandlerVtbl *lpVtbl;
    ULONG ref;
    Host *host;
} EnvHandler;

static HRESULT STDMETHODCALLTYPE Env_QueryInterface(
    ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler *This,
    REFIID riid, void **ppv) {
    if (IsEqualIID(riid, &IID_IUnknown) ||
        IsEqualIID(riid, &IID_ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler)) {
        *ppv = This;
        ((EnvHandler *)This)->ref++;
        return S_OK;
    }
    *ppv = NULL;
    return E_NOINTERFACE;
}
static ULONG STDMETHODCALLTYPE Env_AddRef(
    ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler *This) {
    return ++((EnvHandler *)This)->ref;
}
static ULONG STDMETHODCALLTYPE Env_Release(
    ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler *This) {
    ULONG r = --((EnvHandler *)This)->ref;
    if (r == 0) free(This);
    return r;
}
static HRESULT STDMETHODCALLTYPE Env_Invoke(
    ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler *This,
    HRESULT error_code, ICoreWebView2Environment *created_env) {
    Host *h = ((EnvHandler *)This)->host;
    if (FAILED(error_code) || !created_env) {
        fprintf(stdout, "ERROR env 0x%08X\n", (unsigned)error_code);
        fflush(stdout);
        return S_OK;
    }
    h->env = created_env;
    h->env->lpVtbl->AddRef(h->env);

    EnvHandler *handler = (EnvHandler *)calloc(1, sizeof(EnvHandler));
    handler->host = h;
    handler->ref = 1;
    handler->lpVtbl = (const ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandlerVtbl *)&CTRL_VTBL;
    ICoreWebView2CreateCoreWebView2ControllerCompletedHandler *ch =
        (ICoreWebView2CreateCoreWebView2ControllerCompletedHandler *)handler;
    HRESULT hr = h->env->lpVtbl->CreateCoreWebView2Controller(h->env, h->hwnd, ch);
    if (FAILED(hr)) {
        fprintf(stdout, "ERROR create_controller 0x%08X\n", (unsigned)hr);
        fflush(stdout);
    }
    return S_OK;
}
static const ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandlerVtbl ENV_VTBL = {
    Env_QueryInterface, Env_AddRef, Env_Release, Env_Invoke
};

/* 控制器回调（复用 EnvHandler 结构，Invoke 中按 env 是否为空区分） */
static HRESULT STDMETHODCALLTYPE Ctrl_Invoke(
    ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler *This,
    HRESULT error_code, ICoreWebView2Controller *created_ctrl) {
    Host *h = ((EnvHandler *)This)->host;
    if (FAILED(error_code) || !created_ctrl) {
        fprintf(stdout, "ERROR controller 0x%08X\n", (unsigned)error_code);
        fflush(stdout);
        return S_OK;
    }
    h->ctrl = created_ctrl;
    h->ctrl->lpVtbl->AddRef(h->ctrl);
    RECT rc;
    GetClientRect(h->hwnd, &rc);
    h->ctrl->lpVtbl->put_Bounds(h->ctrl, rc);
    ICoreWebView2 *web = NULL;
    HRESULT hr = h->ctrl->lpVtbl->get_CoreWebView2(h->ctrl, &web);
    if (SUCCEEDED(hr) && web) {
        h->web = web;
        h->ctrl->lpVtbl->put_IsVisible(h->ctrl, TRUE);
        hr = h->web->lpVtbl->Navigate(h->web, h->url);
        h->ready = TRUE;
        fprintf(stdout, "READY 0x%08X\n", (unsigned)hr);
        fflush(stdout);
    } else {
        fprintf(stdout, "ERROR get_webview 0x%08X\n", (unsigned)hr);
        fflush(stdout);
    }
    return S_OK;
}
static const ICoreWebView2CreateCoreWebView2ControllerCompletedHandlerVtbl CTRL_VTBL = {
    (HRESULT (STDMETHODCALLTYPE *)(ICoreWebView2CreateCoreWebView2ControllerCompletedHandler *, REFIID, void **))Env_QueryInterface,
    (ULONG (STDMETHODCALLTYPE *)(ICoreWebView2CreateCoreWebView2ControllerCompletedHandler *))Env_AddRef,
    (ULONG (STDMETHODCALLTYPE *)(ICoreWebView2CreateCoreWebView2ControllerCompletedHandler *))Env_Release,
    (HRESULT (STDMETHODCALLTYPE *)(ICoreWebView2CreateCoreWebView2ControllerCompletedHandler *, HRESULT, ICoreWebView2Controller *))Ctrl_Invoke
};

/* ---------- 窗口过程 ---------- */
/* 同步 WebView2 可见性：面板隐藏/最小化时页面进入 hidden（前端暂停自动刷新），恢复显示时重新可见 */
static void set_web_visible(BOOL visible) {
    if (g_host.ctrl) {
        g_host.ctrl->lpVtbl->put_IsVisible(g_host.ctrl, visible ? TRUE : FALSE);
    }
}

/* ---------- 窗口位置/大小持久化（runtime/window_state.json） ---------- */
static BOOL json_get_int(const char *s, const char *key, int *out) {
    char pat[64];
    _snprintf(pat, sizeof(pat), "\"%s\"", key);
    pat[sizeof(pat) - 1] = 0;
    const char *p = strstr(s, pat);
    if (!p) return FALSE;
    p += strlen(pat);
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n' || *p == ':') p++;
    if (!*p) return FALSE;
    char *end = NULL;
    long v = strtol(p, &end, 10);
    if (end == p) return FALSE;
    *out = (int)v;
    return TRUE;
}

static BOOL json_get_bool(const char *s, const char *key) {
    char pat[64];
    _snprintf(pat, sizeof(pat), "\"%s\"", key);
    pat[sizeof(pat) - 1] = 0;
    const char *p = strstr(s, pat);
    if (!p) return FALSE;
    p += strlen(pat);
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n' || *p == ':') p++;
    return strncmp(p, "true", 4) == 0;
}

/* 默认窗口大小：在 1680×1000 与屏幕工作区之间取较小值并居中，保证设备列表状态列有足够宽度 */
static void default_window_rect(RECT *out) {
    RECT work;
    work.left = 0; work.top = 0; work.right = 1280; work.bottom = 800;
    if (!SystemParametersInfoW(SPI_GETWORKAREA, 0, &work, 0) ||
        work.right <= work.left || work.bottom <= work.top) {
        work.left = 0; work.top = 0; work.right = 1280; work.bottom = 800;
    }
    int workW = work.right - work.left;
    int workH = work.bottom - work.top;
    int w = DEFAULT_WIN_W, h = DEFAULT_WIN_H;
    int maxW = workW > 480 ? workW - 80 : workW;
    int maxH = workH > 360 ? workH - 80 : workH;
    if (w > maxW) w = maxW;
    if (h > maxH) h = maxH;
    if (w < 320) w = 320;
    if (h < 240) h = 240;
    out->left = work.left + (workW - w) / 2;
    out->top = work.top + (workH - h) / 2;
    out->right = out->left + w;
    out->bottom = out->top + h;
}

/* 读取上次保存的窗口位置/大小；若位置已不在任何显示器工作区内则返回 FALSE 回退默认值 */
static BOOL load_window_state(RECT *out, BOOL *maximized) {
    if (!g_host.state_file[0]) return FALSE;
    FILE *f = _wfopen(g_host.state_file, L"rb");
    if (!f) return FALSE;
    char buf[1024];
    size_t n = fread(buf, 1, sizeof(buf) - 1, f);
    fclose(f);
    buf[n] = 0;
    int x, y, w, h;
    if (!json_get_int(buf, "x", &x) || !json_get_int(buf, "y", &y) ||
        !json_get_int(buf, "width", &w) || !json_get_int(buf, "height", &h)) return FALSE;
    if (w < 480 || h < 360 || w > 20000 || h > 20000) return FALSE;
    RECT r;
    r.left = x; r.top = y; r.right = x + w; r.bottom = y + h;
    HMONITOR mon = MonitorFromRect(&r, MONITOR_DEFAULTTONULL);
    if (!mon) return FALSE;
    MONITORINFO mi;
    mi.cbSize = sizeof(mi);
    if (!GetMonitorInfoW(mon, &mi)) return FALSE;
    RECT inter;
    if (!IntersectRect(&inter, &r, &mi.rcWork)) return FALSE;
    if ((inter.right - inter.left) < 120 || (inter.bottom - inter.top) < 60) return FALSE;
    int workW = mi.rcWork.right - mi.rcWork.left;
    int workH = mi.rcWork.bottom - mi.rcWork.top;
    if (w > workW) w = workW;
    if (h > workH) h = workH;
    int nx = x, ny = y;
    if (nx + w > mi.rcWork.right) nx = mi.rcWork.right - w;
    if (nx < mi.rcWork.left) nx = mi.rcWork.left;
    if (ny + h > mi.rcWork.bottom) ny = mi.rcWork.bottom - h;
    if (ny < mi.rcWork.top) ny = mi.rcWork.top;
    out->left = nx; out->top = ny; out->right = nx + w; out->bottom = ny + h;
    *maximized = json_get_bool(buf, "maximized") ? TRUE : FALSE;
    return TRUE;
}

/* 保存当前窗口正常位置矩形与最大化状态（隐藏/最小化时仍记录还原后的位置） */
static void save_window_state(void) {
    if (!g_host.hwnd || !g_host.state_file[0]) return;
    WINDOWPLACEMENT wp;
    wp.length = sizeof(wp);
    if (!GetWindowPlacement(g_host.hwnd, &wp)) return;
    RECT r = wp.rcNormalPosition;
    int w = r.right - r.left;
    int h = r.bottom - r.top;
    if (w < 320 || h < 240) return;
    WCHAR tmp[MAX_PATH + 16];
    _snwprintf(tmp, MAX_PATH + 15, L"%s.tmp", g_host.state_file);
    tmp[MAX_PATH + 15] = 0;
    FILE *f = _wfopen(tmp, L"wb");
    if (!f) return;
    fprintf(f, "{\n  \"x\": %d,\n  \"y\": %d,\n  \"width\": %d,\n  \"height\": %d,\n  \"maximized\": %s\n}\n",
            (int)r.left, (int)r.top, w, h, g_host.is_maximized ? "true" : "false");
    fclose(f);
    if (!MoveFileExW(tmp, g_host.state_file, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        _wremove(g_host.state_file);
        MoveFileExW(tmp, g_host.state_file, MOVEFILE_REPLACE_EXISTING);
    }
}

static void remember_maximized_now(void) {
    if (g_host.hwnd && IsWindowVisible(g_host.hwnd)) {
        g_host.is_maximized = IsZoomed(g_host.hwnd) ? TRUE : FALSE;
    }
}

static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    switch (msg) {
    case WM_SIZE:
        if (g_host.ctrl) {
            RECT rc;
            GetClientRect(hwnd, &rc);
            g_host.ctrl->lpVtbl->put_Bounds(g_host.ctrl, rc);
            if (wParam == SIZE_MINIMIZED) {
                set_web_visible(FALSE);
            } else {
                if (IsWindowVisible(hwnd)) g_host.is_maximized = (wParam == SIZE_MAXIMIZED);
                if (wParam == SIZE_RESTORED || wParam == SIZE_MAXIMIZED) set_web_visible(TRUE);
                SetTimer(hwnd, TIMER_SAVE_STATE, 400, NULL);
            }
        }
        return 0;
    case WM_MOVE:
        if (g_host.ctrl && IsWindowVisible(hwnd) && !IsIconic(hwnd)) {
            SetTimer(hwnd, TIMER_SAVE_STATE, 400, NULL);
        }
        return 0;
    case WM_TIMER:
        if (wParam == TIMER_SAVE_STATE) {
            KillTimer(hwnd, TIMER_SAVE_STATE);
            save_window_state();
            return 0;
        }
        return DefWindowProcW(hwnd, msg, wParam, lParam);
    case WM_CLOSE:
        remember_maximized_now();
        KillTimer(hwnd, TIMER_SAVE_STATE);
        save_window_state();
        ShowWindow(hwnd, SW_HIDE);
        set_web_visible(FALSE);
        fprintf(stdout, "HIDDEN\n");
        fflush(stdout);
        return 0;
    case APP_SHOW:
        if (IsIconic(hwnd)) {
            ShowWindow(hwnd, SW_RESTORE);
        } else if (!IsWindowVisible(hwnd)) {
            ShowWindow(hwnd, g_host.is_maximized ? SW_SHOWMAXIMIZED : SW_SHOW);
        } else {
            ShowWindow(hwnd, SW_SHOW);
        }
        set_web_visible(TRUE);
        SetForegroundWindow(hwnd);
        return 0;
    case APP_HIDE:
        remember_maximized_now();
        KillTimer(hwnd, TIMER_SAVE_STATE);
        save_window_state();
        ShowWindow(hwnd, SW_HIDE);
        set_web_visible(FALSE);
        return 0;
    case APP_RELOAD:
        if (g_host.web) g_host.web->lpVtbl->Navigate(g_host.web, g_host.url);
        return 0;
    case APP_EXIT:
        remember_maximized_now();
        KillTimer(hwnd, TIMER_SAVE_STATE);
        save_window_state();
        PostQuitMessage(0);
        return 0;
    default:
        return DefWindowProcW(hwnd, msg, wParam, lParam);
    }
}

/* ---------- stdin 命令监听线程 ---------- */
static DWORD WINAPI StdinThread(LPVOID arg) {
    (void)arg;
    char line[128];
    while (fgets(line, sizeof(line), stdin)) {
        if (strncmp(line, "SHOW", 4) == 0) PostMessageW(g_host.hwnd, APP_SHOW, 0, 0);
        else if (strncmp(line, "HIDE", 4) == 0) PostMessageW(g_host.hwnd, APP_HIDE, 0, 0);
        else if (strncmp(line, "RELOAD", 6) == 0) PostMessageW(g_host.hwnd, APP_RELOAD, 0, 0);
        else if (strncmp(line, "EXIT", 4) == 0) PostMessageW(g_host.hwnd, APP_EXIT, 0, 0);
    }
    PostMessageW(g_host.hwnd, APP_EXIT, 0, 0);
    return 0;
}

int wmain(int argc, WCHAR **argv) {
    if (argc < 4) {
        fprintf(stderr, "usage: MXDexWebViewHost <url> <userDataFolder> <loaderDll> [windowStateFile]\n");
        return 1;
    }
    wcsncpy_s(g_host.url, 2048, argv[1], _TRUNCATE);
    wcsncpy_s(g_host.user_data, MAX_PATH, argv[2], _TRUNCATE);
    if (argc >= 5) {
        wcsncpy_s(g_host.state_file, MAX_PATH, argv[4], _TRUNCATE);
    } else {
        _snwprintf(g_host.state_file, MAX_PATH - 1, L"%s\\..\\window_state.json", g_host.user_data);
        g_host.state_file[MAX_PATH - 1] = 0;
    }

    HMODULE shcore = LoadLibraryW(L"shcore.dll");
    if (shcore) {
        HRESULT (WINAPI *setDpi)(int) = (void *)GetProcAddress(shcore, "SetProcessDpiAwareness");
        if (setDpi) setDpi(2);
        FreeLibrary(shcore);
    } else {
        SetProcessDPIAware();
    }
    CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);

    g_loader = LoadLibraryW(argv[3]);
    if (!g_loader) {
        fprintf(stdout, "ERROR loader\n"); fflush(stdout);
        return 2;
    }
    HRESULT (WINAPI *create_env)(PCWSTR, PCWSTR, ICoreWebView2EnvironmentOptions *,
                                 ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler *) =
        (void *)GetProcAddress(g_loader, "CreateCoreWebView2EnvironmentWithOptions");
    if (!create_env) {
        fprintf(stdout, "ERROR proc\n"); fflush(stdout);
        return 3;
    }

    HINSTANCE inst = GetModuleHandleW(NULL);
    HICON hIconBig = (HICON)LoadImageW(inst, MAKEINTRESOURCEW(IDI_APP_ICON), IMAGE_ICON,
                                       GetSystemMetrics(SM_CXICON), GetSystemMetrics(SM_CYICON), 0);
    HICON hIconSmall = (HICON)LoadImageW(inst, MAKEINTRESOURCEW(IDI_APP_ICON), IMAGE_ICON,
                                         GetSystemMetrics(SM_CXSMICON), GetSystemMetrics(SM_CYSMICON), 0);
    if (!hIconBig) hIconBig = LoadIconW(NULL, IDI_APPLICATION);
    if (!hIconSmall) hIconSmall = hIconBig;

    WNDCLASSW wc = {0};
    wc.lpfnWndProc = WndProc;
    wc.hInstance = inst;
    wc.lpszClassName = L"MXDexWebView2HostClass";
    wc.hCursor = LoadCursorW(NULL, IDC_ARROW);
    wc.hIcon = hIconBig;
    RegisterClassW(&wc);

    RECT win_rect;
    BOOL start_maximized = FALSE;
    if (!load_window_state(&win_rect, &start_maximized)) {
        default_window_rect(&win_rect);
        start_maximized = FALSE;
    }
    g_host.is_maximized = start_maximized;
    int win_w = win_rect.right - win_rect.left;
    int win_h = win_rect.bottom - win_rect.top;
    g_host.hwnd = CreateWindowExW(0, wc.lpszClassName, L"MXDexDeviceController - 设备控制中心",
                                  WS_OVERLAPPEDWINDOW, win_rect.left, win_rect.top,
                                  win_w, win_h, NULL, NULL, inst, NULL);
    if (!g_host.hwnd) {
        fprintf(stdout, "ERROR window\n"); fflush(stdout);
        return 4;
    }
    SendMessageW(g_host.hwnd, WM_SETICON, ICON_BIG, (LPARAM)hIconBig);
    SendMessageW(g_host.hwnd, WM_SETICON, ICON_SMALL, (LPARAM)hIconSmall);
    ShowWindow(g_host.hwnd, start_maximized ? SW_SHOWMAXIMIZED : SW_SHOW);
    UpdateWindow(g_host.hwnd);

    EnvHandler *eh = (EnvHandler *)calloc(1, sizeof(EnvHandler));
    eh->lpVtbl = &ENV_VTBL;
    eh->ref = 1;
    eh->host = &g_host;
    HRESULT hr = create_env(NULL, g_host.user_data, NULL,
        (ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler *)eh);
    if (FAILED(hr)) {
        fprintf(stdout, "ERROR create_env 0x%08X\n", (unsigned)hr); fflush(stdout);
        return 5;
    }
    /* 控制器创建使用独立 vtable（Ctrl_Invoke） */
    /* 注意：Env_Invoke 内部创建的回调需使用 CTRL_VTBL，见下方修正 */

    CreateThread(NULL, 0, StdinThread, NULL, 0, NULL);

    MSG msg;
    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    if (g_host.web) g_host.web->lpVtbl->Release(g_host.web);
    if (g_host.ctrl) g_host.ctrl->lpVtbl->Close(g_host.ctrl), g_host.ctrl->lpVtbl->Release(g_host.ctrl);
    if (g_host.env) g_host.env->lpVtbl->Release(g_host.env);
    if (g_loader) FreeLibrary(g_loader);
    CoUninitialize();
    fprintf(stdout, "EXITED\n"); fflush(stdout);
    return 0;
}
