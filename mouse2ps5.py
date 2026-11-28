"""Mouse2PS5: relative mouse input to virtual Xbox controller (Windows)."""
import argparse
import ctypes as C
from ctypes import wintypes as W
import threading
from pynput import mouse, keyboard
import vgamepad as vg

U = C.WinDLL('user32', use_last_error=True)
K = C.WinDLL('kernel32', use_last_error=True)
LRESULT = C.c_ssize_t
WNDPROC = C.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

class WindowClass(C.Structure):
    _fields_ = [('style', W.UINT), ('proc', WNDPROC), ('clsExtra', C.c_int),
                ('wndExtra', C.c_int), ('instance', W.HINSTANCE), ('icon', W.HANDLE),
                ('cursor', W.HANDLE), ('background', W.HANDLE), ('menu', W.LPCWSTR),
                ('name', W.LPCWSTR)]

class Device(C.Structure):
    _fields_ = [('page', W.USHORT), ('usage', W.USHORT), ('flags', W.DWORD), ('target', W.HWND)]

class Header(C.Structure):
    _fields_ = [('type', W.DWORD), ('size', W.DWORD), ('device', W.HANDLE), ('param', W.WPARAM)]

class RawMouse(C.Structure):
    _fields_ = [('flags', W.USHORT), ('buttons', W.ULONG), ('rawButtons', W.ULONG),
                ('x', W.LONG), ('y', W.LONG), ('extra', W.ULONG)]

def api(dll, name, result, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = result, args
    return f

instance = api(K, 'GetModuleHandleW', W.HMODULE, W.LPCWSTR)(None)
register = api(U, 'RegisterClassW', W.ATOM, C.POINTER(WindowClass))
create = api(U, 'CreateWindowExW', W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
             C.c_int, C.c_int, C.c_int, C.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID)
defproc = api(U, 'DefWindowProcW', LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
raw_register = api(U, 'RegisterRawInputDevices', W.BOOL, C.POINTER(Device), W.UINT, W.UINT)
raw_read = api(U, 'GetRawInputData', W.UINT, W.HANDLE, W.UINT, W.LPVOID, C.POINTER(W.UINT), W.UINT)
peek = api(U, 'PeekMessageW', W.BOOL, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT)
dispatch = api(U, 'DispatchMessageW', LRESULT, C.POINTER(W.MSG))
destroy = api(U, 'DestroyWindow', W.BOOL, W.HWND)

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--sensitivity-x', type=float, default=0.045)
parser.add_argument('--sensitivity-y', type=float, default=0.045)
parser.add_argument('--smoothing', type=float, default=0.45)
parser.add_argument('--deadzone', type=float, default=0.0, help='Minimum nonzero stick output (0 to <1)')
parser.add_argument('--invert-y', action='store_true')
a = parser.parse_args()
if not (0 < a.smoothing <= 1 and 0 <= a.deadzone < 1 and a.sensitivity_x > 0 and a.sensitivity_y > 0):
    parser.error('Invalid sensitivity, smoothing or deadzone')
lock = threading.RLock()
stop = threading.Event()
active = False
dx = dy = 0
left = right = False
held = set()
suppressed = set()
keys = set()
# Logical Windows virtual-key codes, independent of physical AZERTY positions.
B = vg.XUSB_BUTTON
button_map = {
    0x20: B.XUSB_GAMEPAD_A,  # Space / Cross
    0x43: B.XUSB_GAMEPAD_B,  # C / Circle
    0x46: B.XUSB_GAMEPAD_Y,  # F / Triangle
    0x41: B.XUSB_GAMEPAD_RIGHT_SHOULDER,  # A / R1
    0x45: B.XUSB_GAMEPAD_X,  # E / Square (provisional)
    0x25: B.XUSB_GAMEPAD_DPAD_LEFT,
    0x26: B.XUSB_GAMEPAD_DPAD_UP,
    0x27: B.XUSB_GAMEPAD_DPAD_RIGHT,
    0x28: B.XUSB_GAMEPAD_DPAD_DOWN,
    0x0D: B.XUSB_GAMEPAD_A,
    0x1B: B.XUSB_GAMEPAD_B,
    0x4F: B.XUSB_GAMEPAD_START,
    0x54: B.XUSB_GAMEPAD_BACK,
}
movement_keys = {0x5A, 0x53, 0x51, 0x44}
keyboard_suppressed = set()


@WNDPROC
def wndproc(hwnd, msg, wp, lp):
    global dx, dy
    if msg == 0x00FF:  # WM_INPUT
        size = W.UINT()
        if raw_read(lp, 0x10000003, None, C.byref(size), C.sizeof(Header)) == 0 and size.value >= C.sizeof(Header)+C.sizeof(RawMouse):
            buf = C.create_string_buffer(size.value)
            n = raw_read(lp, 0x10000003, buf, C.byref(size), C.sizeof(Header))
            if n == size.value:
                h = Header.from_buffer_copy(buf)
                if h.type == 0:
                    m = RawMouse.from_buffer_copy(buf, C.sizeof(Header))
                    if not m.flags & 1:  # relative devices only
                        with lock:
                            if active:
                                dx += m.x
                                dy += m.y
    return defproc(hwnd, msg, wp, lp)

wc = WindowClass(proc=wndproc, instance=instance, name='Mouse2PS5RawInput')
if not register(C.byref(wc)):
    raise C.WinError(C.get_last_error())
hwnd = create(0, wc.name, 'Mouse2PS5', 0, 0, 0, 0, 0, None, None, instance, None)
if not hwnd:
    raise C.WinError(C.get_last_error())
if not raw_register(C.byref(Device(1, 2, 0x100, hwnd)), 1, C.sizeof(Device)):
    destroy(hwnd)
    raise C.WinError(C.get_last_error())

pad = vg.VX360Gamepad()

def reset():
    global dx, dy, left, right
    dx = dy = 0
    left = right = False
    keys.clear()
    pad.reset()
    pad.update()

def mouse_filter(msg, data):
    global left, right
    if msg not in (0x201, 0x202, 0x204, 0x205):
        return True
    button = 'left' if msg in (0x201, 0x202) else 'right'
    down = msg in (0x201, 0x204)
    with lock:
        block = (active and down) or button in suppressed
        if block:
            if down: suppressed.add(button)
            else: suppressed.discard(button)
        if active:
            if button == 'left': left = down
            else: right = down
    if block:
        ml.suppress_event()
    return True

def keyboard_filter(msg, data):
    global active
    if msg not in (0x100, 0x101, 0x104, 0x105):
        return True
    vk = int(data.vkCode)
    down = msg in (0x100, 0x104)
    block = False
    with lock:
        if vk in (0x77, 0x7B):  # F8 / F12
            block = True
            if down and vk not in held:
                held.add(vk)
                active = not active if vk == 0x77 else False
                reset()
                print('ENABLED' if active else 'DISABLED', flush=True)
                if vk == 0x7B:
                    stop.set()
            elif not down:
                held.discard(vk)
        elif vk in movement_keys or vk in button_map:
            block = (active and down) or vk in keyboard_suppressed
            if down and block:
                keyboard_suppressed.add(vk)
            elif not down:
                keyboard_suppressed.discard(vk)
            if active and down:
                keys.add(vk)
            elif not down:
                keys.discard(vk)
    if block:
        kl.suppress_event()
    return True

def clamp(v): return max(-1.0, min(1.0, v))
def output(v):
    if abs(v) < 0.01: return 0
    return int((a.deadzone * (1 if v > 0 else -1) + (1-a.deadzone)*v)*32767)

ml = mouse.Listener(win32_event_filter=mouse_filter)
kl = keyboard.Listener(win32_event_filter=keyboard_filter)
print('Mouse2PS5 v0.3 | Unified Input | F8: toggle | F12: exit', flush=True)
print('DISABLED', flush=True)
try:
    ml.start(); kl.start()
    sx = sy = 0.0
    msg = W.MSG()
    while not stop.is_set():
        for _ in range(512):
            if not peek(C.byref(msg), None, 0, 0, 1): break
            dispatch(C.byref(msg))
        with lock:
            if active:
                sx += a.smoothing * (clamp(dx*a.sensitivity_x)-sx)
                sy += a.smoothing * (clamp(dy*a.sensitivity_y*(1 if a.invert_y else -1))-sy)
                dx = dy = 0
                pad.right_joystick(x_value=output(sx), y_value=output(sy))
                lx = int(0x44 in keys) - int(0x51 in keys)
                ly = int(0x5A in keys) - int(0x53 in keys)
                scale = 32767 / max(1.0, (lx*lx + ly*ly)**0.5)
                pad.left_joystick(x_value=int(lx*scale), y_value=int(ly*scale))
                pressed = {button_map[k] for k in keys if k in button_map}
                for button in set(button_map.values()):
                    if button in pressed:
                        pad.press_button(button=button)
                    else:
                        pad.release_button(button=button)
                pad.left_trigger(value=255 if left else 0)
                pad.right_trigger(value=255 if right else 0)
                pad.update()
            else: sx = sy = 0.0
        if not ml.is_alive() or not kl.is_alive():
            raise RuntimeError('Input listener stopped unexpectedly')
        stop.wait(0.01)
finally:
    with lock:
        active = False
        reset()
    ml.stop(); kl.stop(); destroy(hwnd)
    print('Stopped.', flush=True)
