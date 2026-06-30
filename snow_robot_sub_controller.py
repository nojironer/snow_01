# -*- coding: utf-8 -*-
"""GERRI robot-side sub-controller for remove_snow.

이 버전은 w/a/s/d 모터 키와 space 릴레이 키를 함께 처리한다.
중요:
- "space" 문자열을 s/a로 오인하지 않는다.
- W/A/S/D를 제외한 모든 RubberNeck 버튼은 relay key로 snow_robot_controller.py까지 전달한다.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Iterable, Set

from pydantic import BaseModel, Field

from snow_robot_controller import FYConfig, FYMotionController


MOTOR_KEYS = {"w", "a", "s", "d"}
RELAY_KEY_ALIASES = {
    "relay_toggle",
    "relay_toggle_pressed",
    "space",
    "spacebar",
    "key_space",
    "keyboard_space",
    " ",
}
CONTROL_KEYS = MOTOR_KEYS | {"relay_toggle", "relay_toggle_pressed"}


class SimpleStatus(BaseModel):
    """최신 StatusManager가 요구하는 pydantic status 모델."""

    pose: Dict[str, Any] = Field(default_factory=lambda: {
        "position": {"x": None, "y": None, "z": None},
        "orientation": {"yaw": None, "pitch": None, "roll": None},
        "2d": {"x": 0, "y": 0, "th": 0},
    })
    velocity: Dict[str, Any] = Field(default_factory=lambda: {
        "linear": {"x": None, "y": None, "z": None},
        "angular": {"x": None, "y": None, "z": None},
        "2d": {"vx": 0, "vy": 0, "vth": 0},
    })
    battery_state: Dict[str, Any] = Field(default_factory=lambda: {
        "voltage": None,
        "current": None,
        "capacity": None,
        "percentage": None,
        "temperature": None,
        "now_charging": None,
    })
    joint_state: Dict[str, Any] = Field(default_factory=lambda: {
        "name": [],
        "position": [],
        "velocity": [],
        "effort": [],
    })
    path_plan: Dict[str, Any] = Field(default_factory=lambda: {
        "global": None,
        "local": None,
    })
    sensor: Dict[str, Any] = Field(default_factory=lambda: {
        "ultrasonic": None,
        "laser": None,
    })
    map: Dict[str, Any] = Field(default_factory=lambda: {
        "name": None,
        "origin": None,
        "size": None,
        "resolution": None,
    })

    def model_dump(self, *args, **kwargs):
        try:
            return super().model_dump(*args, **kwargs)
        except AttributeError:
            return self.dict(*args, **kwargs)


class SnowRobotSubController:
    def __init__(self, robot_info: dict | None = None, fy_config: dict | None = None):
        robot_info = robot_info or {}
        fy_config = fy_config or {}

        self.robot_id = robot_info.get("id", "snow_robot")
        self.robot_model = robot_info.get("model", "snow")
        self.robot_category = robot_info.get("category", "mobile")
        self.base_controller = None
        self.status = SimpleStatus()
        self._status_running = False
        self._status_thread = None
        self.motion = FYMotionController(FYConfig(**fy_config))
        self._relay_latched = False

    def connect(self):
        print("[SnowRobotSubController] connect")
        self.motion.start()
        self._status_running = True

        if self._status_thread is None or not self._status_thread.is_alive():
            self._status_thread = threading.Thread(target=self._status_loop, daemon=True)
            self._status_thread.start()

    def disconnect(self):
        print("[SnowRobotSubController] disconnect")
        self._status_running = False
        self.motion.stop()

    def _status_loop(self):
        while self._status_running:
            time.sleep(0.5)

    @staticmethod
    def _to_float(value: Any, default: float = 0.0) -> float:
        try:
            if value is None:
                return default
            return float(value)
        except Exception:
            return default

    @staticmethod
    def _keys_from_velocity(vx: Any = None, vy: Any = None, vth: Any = None) -> Set[str]:
        keys: Set[str] = set()
        vx_f = SnowRobotSubController._to_float(vx)
        vy_f = SnowRobotSubController._to_float(vy)
        vth_f = SnowRobotSubController._to_float(vth)

        if vx_f > 0.01:
            keys.add("w")
        elif vx_f < -0.01:
            keys.add("s")

        if vy_f > 0.01:
            keys.add("a")
        elif vy_f < -0.01:
            keys.add("d")

        if vth_f > 0.01:
            keys.add("a")
        elif vth_f < -0.01:
            keys.add("d")

        return keys

    @staticmethod
    def _normalize_single_key(value: Any) -> Set[str]:
        text = str(value).strip().lower()

        if text in RELAY_KEY_ALIASES:
            return {"relay"}

        if text in MOTOR_KEYS:
            return {text}

        return set()

    @staticmethod
    def _normalize_keys(value: Any) -> Set[str]:
        """여러 형태의 입력을 {'w','a','s','d','space'} set으로 변환한다."""

        if value is None:
            return set()

        if isinstance(value, dict):
            # 명시적 key 목록 우선 처리
            for key_name in (
                "keys",
                "key_control",
                "key",
                "pressed",
                "pressed_keys",
                "active_keys",
            ):
                if key_name in value:
                    return SnowRobotSubController._normalize_keys(value.get(key_name))

            keys: Set[str] = set()

            # 별도 space/relay toggle 필드 대응
            for relay_field in ("space", "spacebar", "key_space", "keyboard_space", "relay_toggle", "relay_toggle_pressed"):
                if bool(value.get(relay_field)):
                    keys.add("relay_toggle_pressed")

            # RubberNeck /joy dict: {'axes': [...], 'buttons': [...]}
            axes = value.get("axes")
            if isinstance(axes, (list, tuple)):
                try:
                    ax0 = float(axes[0]) if len(axes) > 0 else 0.0
                    ax1 = float(axes[1]) if len(axes) > 1 else 0.0
                    ax2 = float(axes[2]) if len(axes) > 2 else 0.0

                    # 기존 로그 기준: axes[1] < 0 = 전진
                    if ax1 < -0.2:
                        keys.add("w")
                    elif ax1 > 0.2:
                        keys.add("s")

                    # 회전은 axes[2] 우선, 없으면 axes[0]
                    turn = ax2 if abs(ax2) > abs(ax0) else ax0
                    if turn < -0.2:
                        keys.add("a")
                    elif turn > 0.2:
                        keys.add("d")
                except Exception:
                    pass

            buttons = value.get("buttons")
            if isinstance(buttons, (list, tuple)):
                # raw /joy 파서는 이동 버튼만 처리한다.
                # Space 토글은 RubberNeckJoyStickHandler의 rising edge에서 직접 처리한다.
                movement_button_map = {
                    12: "w",
                    13: "s",
                    14: "a",
                    15: "d",
                }

                for idx, key in movement_button_map.items():
                    try:
                        if idx < len(buttons) and int(buttons[idx]) == 1:
                            keys.add(key)
                    except Exception:
                        pass

            keys |= SnowRobotSubController._keys_from_velocity(
                vx=value.get("vx", value.get("linear_x", value.get("linear", None))),
                vy=value.get("vy", value.get("linear_y", None)),
                vth=value.get("vth", value.get("wz", value.get("angular", value.get("angular_z", None)))),
            )

            for k in MOTOR_KEYS:
                if bool(value.get(k)) or bool(value.get(k.upper())):
                    keys.add(k)

            return keys

        if isinstance(value, str):
            text = value.strip().lower()

            # 매우 중요:
            # "space"를 글자 단위로 풀면 s/a가 되어 모터 명령으로 오인된다.
            if text in RELAY_KEY_ALIASES:
                return {"relay_toggle_pressed"}

            if text in ("", "stop", "x", "none", "null"):
                return set()

            normalized = (
                text.replace("key_", "key_")
                .replace("+", " ")
                .replace(",", " ")
                .replace("/", " ")
            )
            parts = normalized.split()

            if len(parts) > 1:
                keys: Set[str] = set()
                for p in parts:
                    keys |= SnowRobotSubController._normalize_single_key(p)
                return keys

            # 단일 문자인 w/a/s/d만 허용.
            # "space" 같은 긴 문자열을 문자 단위로 해석하지 않는다.
            if len(text) == 1:
                return SnowRobotSubController._normalize_single_key(text)

            return set()

        if isinstance(value, Iterable):
            keys: Set[str] = set()
            for item in value:
                keys |= SnowRobotSubController._normalize_keys(item)
            return keys

        return set()

    def on_message(self, topic=None, value=None, option=None, raw=None):
        topic_text = str(topic or "").lower()
        print(f"[SnowRobotSubController] RX topic={topic_text} value={value}")

        if topic_text in ("move", "/move", "joy", "/joy", "cmd_vel", "/cmd_vel"):
            self.move(value=value, option=option)
            return

        if topic_text in ("stop", "/stop", "open", "/open"):
            self.stop(value=value, option=option)
            return

        if topic_text in ("key_mouse_control", "keyboard", "key"):
            self.move(value=value, option=option)
            return

        keys = self._normalize_keys(value)
        if "relay_toggle_pressed" in keys:
            self.toggle_relay()
            keys.discard("relay_toggle_pressed")

        if keys:
            self.motion.set_keys(keys)
            print(f"[SnowRobotSubController] inferred keys={sorted(keys)}")
            return

        print(f"[SnowRobotSubController] ignored topic={topic_text}")

    def toggle_relay(self):
        """Space rising edge에서만 호출한다.

        릴레이 상태는 모터 키와 완전히 분리된다.
        W/A/S/D 주행 중에는 이 상태를 절대 바꾸지 않는다.
        """
        self._relay_latched = self.motion.toggle_relay_latched()
        print(f"[SnowRobotSubController] SPACE toggle -> relay_latched={self._relay_latched}")
        return self._relay_latched

    def move(self, value=None, option=None, **kwargs):
        keys: Set[str] = set()

        if value is not None:
            keys |= self._normalize_keys(value)

        if kwargs:
            if "keys" in kwargs:
                keys |= self._normalize_keys(kwargs.get("keys"))

            keys |= self._keys_from_velocity(
                vx=kwargs.get("vx", kwargs.get("linear_x", kwargs.get("linear", None))),
                vy=kwargs.get("vy", kwargs.get("linear_y", None)),
                vth=kwargs.get("vth", kwargs.get("wz", kwargs.get("angular", kwargs.get("angular_z", None)))),
            )

            for k in MOTOR_KEYS:
                if bool(kwargs.get(k)) or bool(kwargs.get(k.upper())):
                    keys.add(k)

            for relay_field in ("space", "spacebar", "key_space", "keyboard_space", "relay_toggle", "relay_toggle_pressed"):
                if bool(kwargs.get(relay_field)):
                    keys.add("relay_toggle_pressed")

        if "relay_toggle_pressed" in keys:
            self.toggle_relay()
            keys.discard("relay_toggle_pressed")

        # relay 토큰은 모터 키셋으로 넘기지 않는다.
        # 릴레이 상태는 FYMotionController 내부 latch만 사용한다.
        keys.discard("relay")
        keys.discard("relay_toggle")

        if keys:
            self.motion.set_keys(keys)
        else:
            self.motion.clear_keys()

        motor_keys = sorted(k for k in keys if k in MOTOR_KEYS)
        print(
            f"[SnowRobotSubController] move motor_keys={motor_keys or '-'} "
            f"relay_latched={self._relay_latched} all_keys={sorted(keys) or '-'} kwargs={kwargs}"
        )

    def stop(self, value=None, option=None):
        self.motion.clear_keys()
        print("[SnowRobotSubController] stop")

    def change_mode(self, value=None, option=None):
        print("[SnowRobotSubController] change_mode", value, option)

    def move_waypoint(self, value=None, option=None):
        print("[SnowRobotSubController] move_waypoint", value, option)

    def move_coord(self, value=None, option=None):
        print("[SnowRobotSubController] move_coord", value, option)

    def dock(self, value=None, option=None):
        print("[SnowRobotSubController] dock", value, option)

    def relocate(self, value=None, option=None):
        print("[SnowRobotSubController] relocate", value, option)

    def move_floor(self, value=None, option=None):
        print("[SnowRobotSubController] move_floor", value, option)

    def map_change(self, value=None, option=None):
        print("[SnowRobotSubController] map_change", value, option)

    def hello_universe(self, value=None):
        print("[SnowRobotSubController] hello_universe", value)
        if self.base_controller:
            self.base_controller.send_message({
                "topic": "hello_universe",
                "value": "hello_universe_by_remove_snow",
                "target": "all",
            })
        return "hello_universe_by_remove_snow"
