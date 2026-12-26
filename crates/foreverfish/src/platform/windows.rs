use super::*;
use ::windows::{
    core::{w, Owned, BOOL, PCWSTR, PWSTR},
    Win32::{
        Foundation::{HWND, LPARAM, POINT, RECT, WPARAM},
        Graphics::{
            Dwm::{DwmGetWindowAttribute, DWMWA_CLOAKED},
            Gdi::*,
        },
        Storage::Xps::{PrintWindow, PRINT_WINDOW_FLAGS, PW_CLIENTONLY},
        System::{
            SystemInformation::GetLocalTime,
            Threading::{
                GetCurrentThreadId, OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32,
                PROCESS_QUERY_LIMITED_INFORMATION,
            },
        },
        UI::{
            HiDpi::{SetThreadDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2},
            Input::KeyboardAndMouse::*,
            WindowsAndMessaging::*,
        },
    },
};
use anyhow::{ensure, Context};
use std::{
    sync::mpsc::{self, Receiver},
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

const PW_RENDERFULLCONTENT_FLAG: u32 = 0x0000_0002;
const FOCUS_WAIT: Duration = Duration::from_secs(1);

fn hwnd(window: &Window) -> HWND {
    HWND(window.handle as *mut std::ffi::c_void)
}
fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(Some(0)).collect()
}

pub fn local_hms() -> String {
    let time = unsafe { GetLocalTime() };
    format!("{:02}:{:02}:{:02}", time.wHour, time.wMinute, time.wSecond)
}

fn is_cloaked(handle: HWND) -> bool {
    let mut cloaked: u32 = 0;
    let ok = unsafe {
        DwmGetWindowAttribute(
            handle,
            DWMWA_CLOAKED,
            (&mut cloaked as *mut u32).cast(),
            std::mem::size_of::<u32>() as u32,
        )
    };
    ok.is_ok() && cloaked != 0
}

fn window_ref(handle: HWND) -> Result<Option<Window>> {
    unsafe {
        SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        if !IsWindow(Some(handle)).as_bool() {
            return Ok(None);
        }
        let mut pid = 0;
        GetWindowThreadProcessId(handle, Some(&mut pid));
        let length = GetWindowTextLengthW(handle).max(0) as usize;
        let mut text = vec![0u16; length + 1];
        let count = GetWindowTextW(handle, &mut text).max(0) as usize;
        let title = String::from_utf16_lossy(&text[..count]);
        let mut rect = RECT::default();
        GetClientRect(handle, &mut rect)?;
        let mut point = POINT::default();
        ensure!(
            ClientToScreen(handle, &mut point).as_bool(),
            "无法读取窗口位置"
        );
        Ok(Some(Window {
            handle: handle.0 as usize,
            pid,
            title,
            x: point.x,
            y: point.y,
            width: (rect.right - rect.left).max(0) as u32,
            height: (rect.bottom - rect.top).max(0) as u32,
            minimized: IsIconic(handle).as_bool(),
        }))
    }
}

fn client_executable(pid: u32) -> Option<String> {
    unsafe {
        let process = Owned::new(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?);
        let mut path = vec![0u16; 32768];
        let mut length = path.len() as u32;
        QueryFullProcessImageNameW(
            *process,
            PROCESS_NAME_WIN32,
            PWSTR(path.as_mut_ptr()),
            &mut length,
        )
        .ok()?;
        let name = path[..length as usize]
            .rsplit(|&unit| unit == u16::from(b'\\'))
            .next()?;
        Some(String::from_utf16_lossy(name))
    }
}

fn matches_client(window: &Window, custom_title: &str) -> bool {
    let mut class = [0u16; 256];
    let count = unsafe { GetClassNameW(hwnd(window), &mut class) };
    count > 0
        && client_executable(window.pid).is_some_and(|executable| {
            is_client_identity(
                &String::from_utf16_lossy(&class[..count as usize]),
                &executable,
                custom_title,
            )
        })
}

fn visible_windows() -> Result<Vec<Window>> {
    unsafe extern "system" fn enumerate(handle: HWND, data: LPARAM) -> BOOL {
        let found = &mut *(data.0 as *mut Vec<Window>);
        if !IsWindowVisible(handle).as_bool() {
            return BOOL(1);
        }
        if GetWindow(handle, GW_OWNER).is_ok_and(|owner| !owner.0.is_null()) {
            return BOOL(1);
        }
        let ex_style = GetWindowLongW(handle, GWL_EXSTYLE) as u32;
        if (ex_style & WS_EX_TOOLWINDOW.0) != 0 || is_cloaked(handle) {
            return BOOL(1);
        }
        if let Ok(Some(window)) = window_ref(handle) {
            if window.width > 0 && window.height > 0 {
                found.push(window);
            }
        }
        BOOL(1)
    }
    let mut found: Vec<Window> = Vec::new();
    unsafe {
        EnumWindows(
            Some(enumerate),
            LPARAM(&mut found as *mut Vec<Window> as isize),
        )?;
    }
    Ok(found)
}

pub fn windows(title: &str) -> Result<Vec<Window>> {
    let mut found = visible_windows()?;
    found.retain(|window| {
        window.pid != std::process::id()
            && !window.title.starts_with("Forever 钓鱼助手")
            && is_game_title(&window.title, title)
            && matches_client(window, title)
    });
    found.sort_by(|a, b| a.pid.cmp(&b.pid).then(a.handle.cmp(&b.handle)));
    Ok(found)
}

pub fn refresh(window: &Window) -> Result<Option<Window>> {
    Ok(window_ref(hwnd(window))?.filter(|w| w.pid == window.pid))
}

pub fn focused(window: &Window) -> bool {
    unsafe {
        let handle = hwnd(window);
        let mut pid = 0;
        GetForegroundWindow() == handle
            && !IsIconic(handle).as_bool()
            && GetWindowThreadProcessId(handle, Some(&mut pid)) != 0
            && pid == window.pid
    }
}

pub fn current_focus() -> Option<usize> {
    let handle = unsafe { GetForegroundWindow() };
    let raw = handle.0 as usize;
    if raw == 0 {
        None
    } else {
        Some(raw)
    }
}

fn set_foreground(handle: HWND) {
    unsafe {
        let _ = SetForegroundWindow(handle);
        if GetForegroundWindow() == handle {
            return;
        }
        // Windows restricts SetForegroundWindow unless this process recently sent input.
        let down = INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VK_MENU,
                    ..Default::default()
                },
            },
        };
        let up = INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VK_MENU,
                    dwFlags: KEYEVENTF_KEYUP,
                    ..Default::default()
                },
            },
        };
        let _ = SendInput(&[down, up], std::mem::size_of::<INPUT>() as i32);
        let _ = SetForegroundWindow(handle);
    }
}

pub fn focus_window(window: &Window, cancel: &Cancel) -> bool {
    if focused(window) {
        return true;
    }
    set_foreground(hwnd(window));
    let deadline = Instant::now() + FOCUS_WAIT;
    while !focused(window) {
        if cancel.is_cancelled() || Instant::now() >= deadline {
            return false;
        }
        cancel.wait(Duration::from_millis(20));
    }
    true
}

pub fn restore_focus(token: usize, window: &Window) {
    if token == 0 || token == window.handle {
        return;
    }
    if focused(window) {
        let target = HWND(token as *mut std::ffi::c_void);
        if unsafe { IsWindow(Some(target)).as_bool() } {
            set_foreground(target);
        }
    }
}

pub fn capture(window: &Window, region: Region) -> Result<Frame> {
    capture_window(window, region, false)
}

pub fn capture_window(window: &Window, region: Region, own_pixels: bool) -> Result<Frame> {
    let window = refresh(window)?.context("游戏窗口已关闭")?;
    ensure!(!window.minimized, "游戏窗口已最小化，请恢复后重试");
    if own_pixels {
        return capture_own_pixels(&window, region);
    }
    let (x0, y0, x1, y1) = region.pixels(window.width, window.height);
    let (w, h) = (x1.saturating_sub(x0), y1.saturating_sub(y0));
    ensure!(
        w > 0 && h > 0 && w as u64 * h as u64 <= 64_000_000,
        "截图范围无效"
    );
    unsafe {
        struct Gdi {
            screen: HDC,
            memory: HDC,
            bitmap: HBITMAP,
            old: HGDIOBJ,
        }
        impl Drop for Gdi {
            fn drop(&mut self) {
                unsafe {
                    if !self.old.0.is_null() {
                        SelectObject(self.memory, self.old);
                    }
                    if !self.bitmap.0.is_null() {
                        let _ = DeleteObject(HGDIOBJ(self.bitmap.0));
                    }
                    if !self.memory.0.is_null() {
                        let _ = DeleteDC(self.memory);
                    }
                    if !self.screen.0.is_null() {
                        ReleaseDC(None, self.screen);
                    }
                }
            }
        }
        let mut gdi = Gdi {
            screen: GetDC(None),
            memory: HDC::default(),
            bitmap: HBITMAP::default(),
            old: HGDIOBJ::default(),
        };
        ensure!(!gdi.screen.0.is_null(), "无法获取桌面画面");
        gdi.memory = CreateCompatibleDC(Some(gdi.screen));
        ensure!(!gdi.memory.0.is_null(), "无法创建截图设备");
        gdi.bitmap = CreateCompatibleBitmap(gdi.screen, w as i32, h as i32);
        ensure!(!gdi.bitmap.0.is_null(), "无法创建截图位图");
        gdi.old = SelectObject(gdi.memory, HGDIOBJ(gdi.bitmap.0));
        BitBlt(
            gdi.memory,
            0,
            0,
            w as i32,
            h as i32,
            Some(gdi.screen),
            window.x + x0 as i32,
            window.y + y0 as i32,
            SRCCOPY | CAPTUREBLT,
        )?;
        SelectObject(gdi.memory, gdi.old);
        gdi.old = HGDIOBJ::default();
        let mut info = BITMAPINFO::default();
        info.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
        info.bmiHeader.biWidth = w as i32;
        info.bmiHeader.biHeight = -(h as i32);
        info.bmiHeader.biPlanes = 1;
        info.bmiHeader.biBitCount = 32;
        info.bmiHeader.biCompression = BI_RGB.0;
        let mut pixels = vec![0u8; (w * h * 4) as usize];
        ensure!(
            GetDIBits(
                gdi.screen,
                gdi.bitmap,
                0,
                h,
                Some(pixels.as_mut_ptr().cast()),
                &mut info,
                DIB_RGB_COLORS
            ) == h as i32,
            "截图读取失败"
        );
        let rgb: Vec<_> = pixels
            .as_chunks::<4>()
            .0
            .iter()
            .flat_map(|p| [p[2], p[1], p[0]])
            .collect();
        Frame::from_raw(w, h, rgb).context("截图尺寸不匹配")
    }
}

fn capture_own_pixels(window: &Window, region: Region) -> Result<Frame> {
    let w = window.width;
    let h = window.height;
    ensure!(
        w > 0 && h > 0 && w as u64 * h as u64 <= 64_000_000,
        "截图范围无效"
    );
    let handle = hwnd(window);
    let full = unsafe {
        struct OwnGdi {
            handle: HWND,
            window_dc: HDC,
            memory: HDC,
            bitmap: HBITMAP,
            old: HGDIOBJ,
        }
        impl Drop for OwnGdi {
            fn drop(&mut self) {
                unsafe {
                    if !self.old.0.is_null() {
                        SelectObject(self.memory, self.old);
                    }
                    if !self.bitmap.0.is_null() {
                        let _ = DeleteObject(HGDIOBJ(self.bitmap.0));
                    }
                    if !self.memory.0.is_null() {
                        let _ = DeleteDC(self.memory);
                    }
                    if !self.window_dc.0.is_null() {
                        ReleaseDC(Some(self.handle), self.window_dc);
                    }
                }
            }
        }
        let mut gdi = OwnGdi {
            handle,
            window_dc: GetDC(Some(handle)),
            memory: HDC::default(),
            bitmap: HBITMAP::default(),
            old: HGDIOBJ::default(),
        };
        ensure!(!gdi.window_dc.0.is_null(), "无法获取游戏窗口画面");
        gdi.memory = CreateCompatibleDC(Some(gdi.window_dc));
        ensure!(!gdi.memory.0.is_null(), "无法创建窗口截图设备");
        gdi.bitmap = CreateCompatibleBitmap(gdi.window_dc, w as i32, h as i32);
        ensure!(!gdi.bitmap.0.is_null(), "无法创建窗口截图位图");
        gdi.old = SelectObject(gdi.memory, HGDIOBJ(gdi.bitmap.0));
        let flags = PRINT_WINDOW_FLAGS(PW_CLIENTONLY.0 | PW_RENDERFULLCONTENT_FLAG);
        ensure!(
            PrintWindow(handle, gdi.memory, flags).as_bool(),
            "无法后台读取游戏窗口画面，请确认游戏未最小化且未处于独占全屏"
        );
        SelectObject(gdi.memory, gdi.old);
        gdi.old = HGDIOBJ::default();
        let mut info = BITMAPINFO::default();
        info.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
        info.bmiHeader.biWidth = w as i32;
        info.bmiHeader.biHeight = -(h as i32);
        info.bmiHeader.biPlanes = 1;
        info.bmiHeader.biBitCount = 32;
        info.bmiHeader.biCompression = BI_RGB.0;
        let mut pixels = vec![0u8; (w * h * 4) as usize];
        ensure!(
            GetDIBits(
                gdi.memory,
                gdi.bitmap,
                0,
                h,
                Some(pixels.as_mut_ptr().cast()),
                &mut info,
                DIB_RGB_COLORS
            ) == h as i32,
            "窗口截图读取失败"
        );
        let rgb: Vec<_> = pixels
            .as_chunks::<4>()
            .0
            .iter()
            .flat_map(|p| [p[2], p[1], p[0]])
            .collect();
        Frame::from_raw(w, h, rgb).context("窗口截图尺寸不匹配")?
    };
    let (x0, y0, x1, y1) = region.pixels(w, h);
    if (x0, y0, x1, y1) == (0, 0, w, h) {
        return Ok(full);
    }
    ensure!(x1 > x0 && y1 > y0, "截图范围无效");
    Ok(image::imageops::crop_imm(&full, x0, y0, x1 - x0, y1 - y0).to_image())
}

pub fn press(window: &Window, key: &str, hold_ms: u32, cancel: &Cancel) -> Result<bool> {
    if cancel.is_cancelled() || !focused(window) {
        return Ok(false);
    }
    let code = config::key_code(key).context("不支持的按键")?;
    unsafe {
        // Games may read the hardware scan code rather than the virtual key; send both.
        let scan = MapVirtualKeyW(code as u32, MAPVK_VK_TO_VSC) as u16;
        let down = INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(code),
                    wScan: scan,
                    ..Default::default()
                },
            },
        };
        ensure!(
            SendInput(&[down], std::mem::size_of::<INPUT>() as i32) == 1,
            "发送按键失败，请确认助手与游戏使用相同的权限级别"
        );
        // Key-up is mandatory even if cancellation or focus loss happens during the hold.
        cancel.wait(Duration::from_millis(hold_ms as u64));
        let up = INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(code),
                    wScan: scan,
                    dwFlags: KEYEVENTF_KEYUP,
                    ..Default::default()
                },
            },
        };
        ensure!(
            SendInput(&[up], std::mem::size_of::<INPUT>() as i32) == 1,
            "释放按键失败"
        );
    }
    Ok(true)
}

pub fn show_error(text: &str) {
    let text = wide(text);
    unsafe {
        MessageBoxW(
            None,
            PCWSTR(text.as_ptr()),
            w!("Forever 钓鱼助手 Rust"),
            MB_OK | MB_ICONERROR,
        );
    }
}

pub struct Hotkeys {
    receiver: Receiver<Hotkey>,
    cancel: Cancel,
    thread: Option<JoinHandle<()>>,
    thread_id: u32,
}

impl Hotkeys {
    pub fn new(game: &config::Game) -> Result<Self> {
        let keys = [game.pause_hotkey.clone(), game.stop_hotkey.clone()];
        let (send, receiver) = mpsc::channel();
        let (ready, opened) = mpsc::sync_channel(1);
        let cancel = Cancel::default();
        let stop = cancel.clone();
        let thread = thread::spawn(move || unsafe {
            let mut registered = Vec::new();
            for (i, key) in keys.iter().enumerate() {
                if key.trim().is_empty() {
                    continue;
                }
                let result = RegisterHotKey(
                    None,
                    i as i32 + 1,
                    MOD_NOREPEAT,
                    config::key_code(key).unwrap_or(0) as u32,
                );
                if let Err(error) = result {
                    for id in registered {
                        let _ = UnregisterHotKey(None, id);
                    }
                    let _ = ready.send(Err(format!(
                        "快捷键 {key} 注册失败，可能被其他程序占用：{error}"
                    )));
                    return;
                }
                registered.push(i as i32 + 1);
            }
            let mut message = MSG::default();
            let _ = PeekMessageW(&mut message, None, 0, 0, PM_NOREMOVE);
            let _ = ready.send(Ok(GetCurrentThreadId()));
            while !stop.is_cancelled() {
                while PeekMessageW(&mut message, None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE).as_bool() {
                    if message.wParam.0 == 1 {
                        let _ = send.send(Hotkey::Pause);
                    } else if message.wParam.0 == 2 {
                        let _ = send.send(Hotkey::Stop);
                    }
                }
                stop.wait(Duration::from_millis(20));
            }
            for id in registered {
                let _ = UnregisterHotKey(None, id);
            }
        });
        let startup = opened
            .recv_timeout(Duration::from_secs(3))
            .context("快捷键线程启动超时")
            .and_then(|result| result.map_err(|s| anyhow::anyhow!(s)));
        let thread_id = match startup {
            Ok(id) => id,
            Err(error) => {
                cancel.cancel();
                let _ = thread.join();
                return Err(error);
            }
        };
        Ok(Self {
            receiver,
            cancel,
            thread: Some(thread),
            thread_id,
        })
    }
    pub fn poll(&self) -> Vec<Hotkey> {
        self.receiver.try_iter().collect()
    }
}

impl Drop for Hotkeys {
    fn drop(&mut self) {
        self.cancel.cancel();
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

pub fn native_smoke() -> Result<serde_json::Value> {
    unsafe {
        let handle = CreateWindowExW(
            WINDOW_EX_STYLE::default(),
            w!("STATIC"),
            w!("魔兽世界 Forever Rust 自检"),
            WS_OVERLAPPEDWINDOW | WS_VISIBLE,
            60,
            80,
            480,
            360,
            None,
            None,
            None,
            None,
        )?;
        struct TestWindow(HWND);
        impl Drop for TestWindow {
            fn drop(&mut self) {
                unsafe {
                    let _ = DestroyWindow(self.0);
                }
            }
        }
        let _window = TestWindow(handle);
        let original = window_ref(handle)?.context("无法创建自检窗口")?;
        ensure!(
            visible_windows()?
                .iter()
                .any(|w| w == &original && is_game_title(&w.title, "Rust 自检")),
            "中文窗口枚举失败"
        );
        ensure!(
            !windows("Rust 自检")?
                .iter()
                .any(|w| w.handle == original.handle),
            "助手自己的窗口不能作为钓鱼目标"
        );
        let first = capture(&original, Region::default())?;
        ensure!(
            first.dimensions() == (original.width, original.height),
            "原生截图尺寸错误"
        );
        let own = capture_window(&original, Region::default(), true)?;
        ensure!(
            own.dimensions() == (original.width, original.height),
            "后台窗口截图尺寸错误"
        );
        SetWindowPos(handle, None, 130, 140, 640, 420, SWP_NOZORDER)?;
        let resized = refresh(&original)?.context("移动后窗口丢失")?;
        let second = capture(&original, Region::default())?;
        ensure!(
            resized.x != original.x && resized.width != original.width,
            "移动或缩放未同步"
        );
        ensure!(
            second.dimensions() == (resized.width, resized.height),
            "缩放后截图未同步"
        );
        let _ = ShowWindow(handle, SW_MINIMIZE);
        ensure!(
            refresh(&original)?.context("最小化后身份丢失")?.minimized,
            "最小化状态错误"
        );
        let _ = ShowWindow(handle, SW_RESTORE);
        ensure!(
            !refresh(&original)?.context("恢复后身份丢失")?.minimized,
            "窗口恢复失败"
        );
        // Verify the shipped F8/F9 defaults without sending real keystrokes.
        let hotkeys = Hotkeys::new(&config::Game::default())?;
        PostThreadMessageW(hotkeys.thread_id, WM_HOTKEY, WPARAM(1), LPARAM(0))?;
        PostThreadMessageW(hotkeys.thread_id, WM_HOTKEY, WPARAM(2), LPARAM(0))?;
        let deadline = std::time::Instant::now() + Duration::from_secs(2);
        let mut delivered = Vec::new();
        while delivered.len() < 2 && std::time::Instant::now() < deadline {
            delivered.extend(hotkeys.poll());
            thread::sleep(Duration::from_millis(10));
        }
        ensure!(
            delivered == vec![Hotkey::Pause, Hotkey::Stop],
            "原生快捷键消息未送达"
        );
        Ok(
            serde_json::json!({ "supported": true, "chinese_window": true, "capture": true,
            "background_capture": true, "move_resize": true, "minimize_restore": true,
            "hotkeys": true }),
        )
    }
}
