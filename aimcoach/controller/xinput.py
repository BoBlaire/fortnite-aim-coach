"""Read-only XInput bindings (ctypes, no packages).

Only *Get* functions are bound. Nothing here can send anything to the controller
or the game: no XInputSetState (rumble), no virtual devices, no remapping.

XInput returns raw stick values (-32768..32767) with no deadzone applied: the
XINPUT_GAMEPAD_*_DEADZONE constants are only suggestions for games, so we see
exactly what the stick reports. dwPacketNumber changes whenever the state
changes (Microsoft promises no step size), which is how the logger spots a new
controller report.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

ERROR_SUCCESS = 0
ERROR_DEVICE_NOT_CONNECTED = 1167

BUTTONS = {  # XINPUT_GAMEPAD_* bit -> short name used in the dashboard
    0x0001: "up", 0x0002: "down", 0x0004: "left", 0x0008: "right",
    0x0010: "menu", 0x0020: "view", 0x0040: "ls", 0x0080: "rs",
    0x0100: "lb", 0x0200: "rb", 0x1000: "a", 0x2000: "b", 0x4000: "x", 0x8000: "y",
}

BATTERY_TYPES = {0: "disconnected", 1: "wired", 2: "alkaline", 3: "nimh", 0xFF: "unknown"}
BATTERY_LEVELS = {0: "empty", 1: "low", 2: "medium", 3: "full"}

# Names for ids we know. Anything else shows its ids, and the owner can name it.
VENDORS = {0x045E: "Microsoft"}
PRODUCTS = {
    (0x045E, 0x0B12): "Xbox Series X|S controller (USB)",
    (0x045E, 0x0B13): "Xbox Series X|S controller (Bluetooth)",
    (0x045E, 0x02EA): "Xbox One S controller (USB)",
    (0x045E, 0x02E0): "Xbox One S controller (Bluetooth)",
    (0x045E, 0x02FD): "Xbox One S controller (Bluetooth)",
}


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [("wButtons", wintypes.WORD), ("bLeftTrigger", ctypes.c_ubyte), ("bRightTrigger", ctypes.c_ubyte),
                ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short),
                ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short)]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", XINPUT_GAMEPAD)]


class XINPUT_VIBRATION(ctypes.Structure):  # only part of the capabilities struct; never sent
    _fields_ = [("wLeftMotorSpeed", wintypes.WORD), ("wRightMotorSpeed", wintypes.WORD)]


class XINPUT_CAPABILITIES(ctypes.Structure):
    _fields_ = [("Type", ctypes.c_ubyte), ("SubType", ctypes.c_ubyte), ("Flags", wintypes.WORD),
                ("Gamepad", XINPUT_GAMEPAD), ("Vibration", XINPUT_VIBRATION)]


class XINPUT_CAPABILITIES_EX(ctypes.Structure):
    _fields_ = [("Capabilities", XINPUT_CAPABILITIES), ("VendorId", wintypes.WORD), ("ProductId", wintypes.WORD),
                ("ProductVersion", wintypes.WORD), ("unk1", wintypes.WORD), ("unk2", wintypes.DWORD)]


class XINPUT_BATTERY_INFORMATION(ctypes.Structure):
    _fields_ = [("BatteryType", ctypes.c_ubyte), ("BatteryLevel", ctypes.c_ubyte)]


SUBTYPES = {1: "gamepad", 2: "wheel", 3: "arcade stick", 4: "flight stick", 5: "dance pad",
            6: "guitar", 7: "guitar", 8: "drum kit", 11: "guitar bass", 19: "arcade pad"}


class XInput:
    """Loads the newest XInput DLL Windows has. Raises OSError if none."""

    def __init__(self):
        self.dll = None
        for name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
            try:
                self.dll = ctypes.WinDLL(name)
                self.dll_name = name
                break
            except OSError:
                continue
        if self.dll is None:
            raise OSError("No XInput DLL found on this PC")
        self._get_state = self.dll.XInputGetState
        self._get_state.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_STATE)]
        self._get_state.restype = wintypes.DWORD
        self._get_caps = self.dll.XInputGetCapabilities
        self._get_caps.argtypes = [wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(XINPUT_CAPABILITIES)]
        self._get_caps.restype = wintypes.DWORD
        self._get_battery = getattr(self.dll, "XInputGetBatteryInformation", None)
        if self._get_battery is not None:
            self._get_battery.argtypes = [wintypes.DWORD, ctypes.c_ubyte, ctypes.POINTER(XINPUT_BATTERY_INFORMATION)]
            self._get_battery.restype = wintypes.DWORD
        # XInputGetCapabilitiesEx is exported only by ordinal 108 (xinput1_4). It is a
        # read-only query that adds the USB vendor/product ids; SDL uses it the same way.
        self._get_caps_ex = None
        if self.dll_name == "xinput1_4":
            try:
                f = self.dll[108]
                f.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(XINPUT_CAPABILITIES_EX)]
                f.restype = wintypes.DWORD
                self._get_caps_ex = f
            except (AttributeError, OSError):
                pass
        self._state = XINPUT_STATE()

    def get_state(self, slot: int, state: XINPUT_STATE | None = None) -> tuple[int, XINPUT_STATE]:
        st = state if state is not None else self._state
        return self._get_state(slot, ctypes.byref(st)), st

    def connected_slots(self) -> list[int]:
        st = XINPUT_STATE()
        return [i for i in range(4) if self._get_state(i, ctypes.byref(st)) == ERROR_SUCCESS]

    def describe(self, slot: int) -> dict:
        """Everything we can learn about the pad in a slot, for the Devices page."""
        info = {"slot": slot, "backend": "xinput", "dll": self.dll_name, "vid": None, "pid": None,
                "subtype": None, "connection": "unknown", "battery": None}
        caps = XINPUT_CAPABILITIES()
        if self._get_caps(slot, 1, ctypes.byref(caps)) == ERROR_SUCCESS:  # 1 = XINPUT_FLAG_GAMEPAD
            info["subtype"] = SUBTYPES.get(caps.SubType, f"type {caps.SubType}")
        if self._get_caps_ex is not None:
            ex = XINPUT_CAPABILITIES_EX()
            if self._get_caps_ex(1, slot, 0, ctypes.byref(ex)) == ERROR_SUCCESS and ex.VendorId:
                info["vid"], info["pid"] = int(ex.VendorId), int(ex.ProductId)
        info["connection"], info["battery"] = self.battery(slot)
        info["name"] = device_name(info["vid"], info["pid"], info["subtype"])
        return info

    def battery(self, slot: int) -> tuple[str, str | None]:
        """(connection, battery level). XInput guesses the connection from the battery type."""
        if self._get_battery is None:
            return "unknown", None
        b = XINPUT_BATTERY_INFORMATION()
        if self._get_battery(slot, 0, ctypes.byref(b)) != ERROR_SUCCESS:  # 0 = BATTERY_DEVTYPE_GAMEPAD
            return "unknown", None
        kind = BATTERY_TYPES.get(b.BatteryType, "unknown")
        if kind == "wired":
            return "wired", None
        if kind in ("alkaline", "nimh"):
            return "wireless", BATTERY_LEVELS.get(b.BatteryLevel, "unknown")
        return "unknown", None


def maybe_virtual(vid: int | None, pid: int | None) -> bool:
    """Steam Input, ViGEm and DS4Windows present their virtual pads as an Xbox 360
    controller (045E:028E); a pad with no ids can't be told apart either. Real Xbox 360
    pads have the same ids, so this is "may be virtual", not "is virtual"."""
    return vid is None or (vid, pid) == (0x045E, 0x028E)


def device_name(vid: int | None, pid: int | None, subtype: str | None = None) -> str:
    if vid is None:
        return "XInput " + (subtype or "controller")
    if (vid, pid) in PRODUCTS:
        return PRODUCTS[(vid, pid)]
    vendor = VENDORS.get(vid, f"VID {vid:04X}")
    return f"{vendor} controller (PID {pid:04X})"


def buttons_list(mask: int) -> list[str]:
    return [name for bit, name in BUTTONS.items() if mask & bit]
