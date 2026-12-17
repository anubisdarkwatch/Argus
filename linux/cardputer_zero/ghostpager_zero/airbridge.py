"""AirBridge remote hardware command helpers (CardputerZero -> Flipper Zero / Cardputer ADV)."""

from __future__ import annotations

from typing import Optional, Tuple

from .protocol import (
    AB_ALERT,
    AB_GPIO_SET,
    AB_HID_KEY,
    AB_IR_TX,
    AB_SUBGHZ_TX,
    AB_SYS_INFO,
    AirBridgeCmd,
)


def parse_airbridge_cli(tokens: list[str], default_dst: int = 1) -> Tuple[Optional[int], Optional[AirBridgeCmd], str]:
    """Parse `/ab ...` tokens into (dst_id, AirBridgeCmd, error_message)."""
    if not tokens:
        return None, None, "Usage: /ab alert [id] | /ab sys [id] | /ab gpio <0|1> <0|1> [id]"

    sub = tokens[0].lower()
    if sub == "alert":
        dst = int(tokens[1]) if len(tokens) > 1 else default_dst
        action = int(tokens[2]) if len(tokens) > 2 else 1
        return dst, AirBridgeCmd(subsys=AB_ALERT, action_id=action), ""
    if sub in ("sys", "sysinfo"):
        dst = int(tokens[1]) if len(tokens) > 1 else default_dst
        return dst, AirBridgeCmd(subsys=AB_SYS_INFO, action_id=0), ""
    if sub == "gpio":
        if len(tokens) < 3:
            return None, None, "Usage: /ab gpio <pin 0|1> <0|1> [dst_id]"
        pin = int(tokens[1])
        val = 1 if int(tokens[2]) else 0
        dst = int(tokens[3]) if len(tokens) > 3 else default_dst
        return dst, AirBridgeCmd(subsys=AB_GPIO_SET, action_id=pin, args=bytes([val])), ""
    if sub == "ir":
        dst = int(tokens[1]) if len(tokens) > 1 else default_dst
        slot = int(tokens[2]) if len(tokens) > 2 else 0
        return dst, AirBridgeCmd(subsys=AB_IR_TX, action_id=slot), ""
    if sub == "subghz":
        dst = int(tokens[1]) if len(tokens) > 1 else default_dst
        slot = int(tokens[2]) if len(tokens) > 2 else 0
        return dst, AirBridgeCmd(subsys=AB_SUBGHZ_TX, action_id=slot), ""
    if sub == "hid":
        if len(tokens) < 2:
            return None, None, "Usage: /ab hid <text> [dst_id]"
        text = tokens[1].encode("utf-8")[:16]
        dst = int(tokens[2]) if len(tokens) > 2 else default_dst
        return dst, AirBridgeCmd(subsys=AB_HID_KEY, action_id=0, args=text), ""
    return None, None, f"Unknown AirBridge subcommand: {sub}"
