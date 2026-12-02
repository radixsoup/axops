"""Read-only interpretations of already observed DaMiao payloads."""
import math
import struct

# Status map and state layout derived from openarm_can. See THIRD_PARTY.md.
STATUS = {
    0: "DISABLED", 1: "ENABLED", 8: "OVERVOLTAGE", 9: "UNDERVOLTAGE",
    10: "OVERCURRENT", 11: "MOS_OVERHEAT", 12: "COIL_OVERHEAT",
    13: "COMMUNICATION_LOST", 14: "OVERLOAD",
}
SPECIAL = {0xFB: "clear_error", 0xFC: "enable", 0xFD: "disable", 0xFE: "set_zero"}
SERVICE = {0x33: "register_read", 0x55: "register_write", 0xCC: "refresh"}


def scale(raw, low, high, bits):
    return raw / ((1 << bits) - 1) * (high - low) + low


def physical(raw, limits):
    if limits is None:
        return None, None, None
    return tuple(scale(value, -limit, limit, bits)
                 for value, limit, bits in zip(raw, limits, (16, 12, 12)))


def state(data, motor):
    q, dq, torque = (data[1] << 8 | data[2], data[3] << 4 | data[4] >> 4,
                     (data[4] & 15) << 8 | data[5])
    position, velocity, tau = physical((q, dq, torque), motor.limits)
    status = data[0] >> 4
    return {
        "kind": "state", "echo_id": data[0] & 15, "status_code": status,
        "status": STATUS.get(status, "UNKNOWN"),
        "fault": status >= 8 if status in STATUS else None,
        "position_rad": position, "velocity_rad_s": velocity, "reported_torque_nm": tau,
        "mosfet_c": data[6], "motor_c": data[7], "raw_position_velocity_torque": [q, dq, torque],
        "quality": "OBSERVED_WITH_PROFILE_SCALE" if motor.limits else "UNCONFIRMED_SCALE",
        "limits": motor.limits, "limits_source": motor.limits_source,
    }


def command(data, mode, motor):
    if mode == "mit":
        if data[:7] == b"\xff" * 7 and data[7] in SPECIAL:
            return {"kind": SPECIAL[data[7]]}
        q, dq, torque = (data[0] << 8 | data[1], data[2] << 4 | data[3] >> 4,
                         (data[6] & 15) << 8 | data[7])
        position, velocity, tau = physical((q, dq, torque), motor.limits)
        return {
            "kind": "mit", "position_rad": position, "velocity_rad_s": velocity, "torque_nm": tau,
            "raw_position_velocity_torque": [q, dq, torque],
            "kp": scale((data[3] & 15) << 8 | data[4], 0, 500, 12),
            "kd": scale(data[5] << 4 | data[6] >> 4, 0, 5, 12),
            "quality": "OBSERVED_WITH_PROFILE_SCALE" if motor.limits else "UNCONFIRMED_SCALE",
            "limits": motor.limits, "limits_source": motor.limits_source,
        }
    if mode == "posforce":
        q, v, current = struct.unpack("<fHH", data)
        if not math.isfinite(q) or v > 10000 or current > 10000:
            return None
        return {"kind": mode, "position_rad": q, "speed_limit_rad_s": v / 100,
                "current_limit_per_unit": current / 10000}
    values = struct.unpack("<ff" if mode == "posvel" else "<f", data)
    if not all(map(math.isfinite, values)):
        return None
    if mode == "posvel":
        return {"kind": mode, "position_rad": values[0], "velocity_rad_s": values[1]}
    return {"kind": mode, "velocity_rad_s": values[0]}


def register(data, kind):
    target = data[0] | data[1] << 8
    result = {"kind": kind, "target_command_id": target}
    if kind != "refresh":
        rid = data[3]
        result.update(register_id=rid, raw_value_hex=data[4:].hex().upper())
    return result
