"""QMP keyboard injection: turn text into QEMU qcodes so the guest can be driven headlessly.

QMP's send-key presses every key in the list simultaneously, so typing one character means
sending exactly one character's chord (plus shift when the glyph needs it).
"""

import time

# Glyphs that require Shift, mapped to the unshifted qcode underneath.
SHIFTED = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7",
    "*": "8", "(": "9", ")": "0", "_": "minus", "+": "equal",
    "{": "bracket_left", "}": "bracket_right", "|": "backslash",
    ":": "semicolon", '"': "apostrophe", "<": "comma", ">": "dot",
    "?": "slash", "~": "grave_accent",
}

# Unshifted glyphs whose qcode name differs from the character itself.
PLAIN = {
    " ": "spc", "-": "minus", "=": "equal", "[": "bracket_left",
    "]": "bracket_right", "\\": "backslash", ";": "semicolon",
    "'": "apostrophe", ",": "comma", ".": "dot", "/": "slash",
    "`": "grave_accent", "\n": "ret", "\t": "tab",
}

# Named keys usable in a chord, e.g. "shift+f10".
NAMED = {"shift", "ctrl", "alt", "ret", "esc", "tab", "spc", "backspace", "delete",
         "up", "down", "left", "right", "home", "end", "pgup", "pgdn",
         "meta_l", "meta_r", "kp_enter", "insert", "caps_lock"}
NAMED |= {f"f{n}" for n in range(1, 13)}


def qcode_for(ch):
    """Return (qcode, needs_shift) for a single character."""
    if ch.isdigit():
        return ch, False
    if ch.isalpha():
        return ch.lower(), ch.isupper()
    if ch in SHIFTED:
        return SHIFTED[ch], True
    if ch in PLAIN:
        return PLAIN[ch], False
    raise ValueError(f"no qcode for {ch!r}")


def send_chord(qmp, chord, hold_ms=40):
    """Send a '+'-joined chord such as 'shift+f10', 'meta_l+r', or a single named key."""
    names = [n.strip().lower() for n in chord.split("+") if n.strip()]
    keys = []
    for name in names:
        if name in NAMED:
            keys.append({"type": "qcode", "data": name})
        elif len(name) == 1:
            # A bare character inside a chord, e.g. the 'r' in meta_l+r.
            code, shift = qcode_for(name)
            if shift:
                keys.append({"type": "qcode", "data": "shift"})
            keys.append({"type": "qcode", "data": code})
        else:
            raise ValueError(f"unknown key name {name!r}; known: {sorted(NAMED)}")
    qmp.cmd("send-key", keys=keys, **{"hold-time": hold_ms})


def type_text(qmp, text, hold_ms=40, delay=0.02):
    """Type a string one character at a time. Returns the number of characters sent."""
    sent = 0
    for ch in text:
        code, shift = qcode_for(ch)
        keys = [{"type": "qcode", "data": code}]
        if shift:
            keys.insert(0, {"type": "qcode", "data": "shift"})
        qmp.cmd("send-key", keys=keys, **{"hold-time": hold_ms})
        sent += 1
        time.sleep(delay)
    return sent
