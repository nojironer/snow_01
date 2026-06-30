#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Robot-side entry point for remove_snow FY-C100 robot.

최신 gyd_ws 기준 수정본.
- gerri.robot.* import 사용하지 않음
- 최신 gerri.utils.common_base_controller.BaseController 기반
- StatusManager가 요구하는 pydantic status는 snow_robot_sub_controller.SimpleStatus에서 제공
- /joy, /move, /stop 같은 target 없는 메시지도 sub_controller로 직접 라우팅
"""

from __future__ import annotations

import os
import sys
import time
from typing import Set, TYPE_CHECKING

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from _and_.and_robot import AdaptiveNetworkDaemon
from gerri.utils.common_base_controller import BaseController
from gerri.interface.joy_handler.core.joystick_handler import JoyMessageHandler
from gerri.interface.joy_handler.protocols.rubbber_neck_joystick import RubberNeckJoyStickProtocol

from snow_robot_config import ROBOT_INFO, VIDEO_INFO, AUDIO_INFO, FY_CONFIG
from snow_robot_sub_controller import SnowRobotSubController

if TYPE_CHECKING:
    from snow_robot_sub_controller import SnowRobotSubController as _SnowRobotSubController


BUTTONS = {
    "A": 0,
    "B": 1,
    "X": 2,
    "Y": 3,
    "LB": 4,
    "RB": 5,
    "NONE_BUTTON1": 6,
    "NONE_BUTTON2": 7,
    "BACK": 8,
    "START": 9,
    "C1": 10,
    "C2": 11,
    "FORWARD": 12,
    "BACKWARD": 13,
    "LEFT": 14,
    "RIGHT": 15,
}

AXES = {
    "AXIS_1_X": 0,
    "AXIS_1_Y": 1,
    "AXIS_2_X": 2,
    "AXIS_2_Y": 3,
    "LT": 4,
    "RT": 5,
}


class SnowRobotBaseController(BaseController):
    """최신 BaseController를 감싼 remove_snow 전용 라우터.

    최신 BaseController는 /joy만 joystick handler로 보내고, 나머지는 target 기반 KRPC로 보낸다.
    RubberNeck에서 /move, /stop, key_mouse_control 등이 target 없이 올 수 있으므로
    여기서 sub_controller.on_message()로 직접 라우팅한다.
    """

    DIRECT_TOPICS = {
        "/joy", "joy",
        "/move", "move",
        "/cmd_vel", "cmd_vel",
        "/open", "open",
        "/stop", "stop",
        "key_mouse_control", "keyboard", "key", "keydown", "keyup", "keypress",
    }

    def __init__(self, robot_info, sub_controller: SnowRobotSubController):
        super().__init__(robot_info, sub_controller_list=[sub_controller])
        self.sub_controller = sub_controller

    def receive_message(self, message):
        if not isinstance(message, dict):
            return

        topic = message.get("topic")
        value = message.get("value")
        option = message.get("option")
        target = message.get("target")
        topic_text = str(topic or "").lower()

        if topic_text in ("/joy", "joy"):
            for handler in self.joystick_message_handler:
                try:
                    handler.receive_message(value or {})
                except Exception as e:
                    print(f"[SnowRobotBaseController] joystick handler error: {e}")
            # /joy는 RubberNeckJoyStickHandler에서 처리한다.
            # raw /joy를 다시 sub_controller로 넘기지 않는다.
            return

        if topic_text in self.DIRECT_TOPICS:
            if target is None or target == "all" or str(target) == self.robot_id or str(target) in self.robot_id:
                try:
                    self.sub_controller.on_message(
                        topic=topic,
                        value=value,
                        option=option,
                        raw=message,
                    )
                except Exception as e:
                    print(f"[SnowRobotBaseController] direct route error: {e}")
            return

        # target 기반 일반 RPC는 최신 BaseController 로직에 맡긴다.
        try:
            super().receive_message(message)
        except Exception as e:
            print(f"[SnowRobotBaseController] receive_message fallback error: {e}")


class RubberNeckJoyStickHandler(JoyMessageHandler):
    """RubberNeck joystick -> SnowRobotSubController.move(keys=...)."""

    def __init__(self, sub_controller=None):
        super().__init__(buttons=BUTTONS, axes=AXES, freq=0.05, psudo_release_event=True)
        self.sub_controller: _SnowRobotSubController = sub_controller
        self.robot_type = self.sub_controller.robot_category.lower() if self.sub_controller else "mobile"
        self.register_callback(self.handle_joy)

        self.last_message = ""
        self.last_keys: Set[str] = set()
        self._space_was_pressed = False

        self._velocity_linear = 0.7
        self._velocity_anguler = 0.4
        self._deadzone = 0.20
        print("[RubberNeckJoyStickHandler] relay key = SPACE toggle latch only")

    def safty_call(self, method_name: str):
        try:
            getattr(self.sub_controller, method_name)()
        except AttributeError:
            message = f"'{method_name}' method is not implemented in {self.robot_type} sub_controller"
            if message != self.last_message:
                print(message)
                self.last_message = message

    @staticmethod
    def _axis_value(axis, default: float = 0.0) -> float:
        try:
            if axis.is_pressed():
                return float(axis.get_value())
        except Exception:
            pass
        return default

    @staticmethod
    def _button_pressed(button) -> bool:
        try:
            return bool(button.is_pressed())
        except Exception:
            return False

    @staticmethod
    def _button_released(button) -> bool:
        try:
            return bool(button.is_released())
        except Exception:
            return False

    def _buttons_to_keys(self, handler: RubberNeckJoyStickProtocol) -> Set[str]:
        """RubberNeck 버튼을 키셋으로 변환한다.

        규칙:
        - FORWARD/BACKWARD/LEFT/RIGHT = 기존 이동 버튼, 즉 W/A/S/D
        - SPACE 키는 RubberNeck에서 A 버튼 b[0]으로 들어온다.
        - SPACE는 누르는 순간에만 sub_controller.toggle_relay()를 호출한다.
        - relay 상태는 motor key와 분리되어 유지된다.
        """
        keys: Set[str] = set()

        # 기존 이동 버튼
        if self._button_pressed(handler.FORWARD):
            keys.add("w")
        if self._button_pressed(handler.BACKWARD):
            keys.add("s")
        if self._button_pressed(handler.LEFT):
            keys.add("a")
        if self._button_pressed(handler.RIGHT):
            keys.add("d")

        # SPACE = A button b[0]
        space_pressed = self._button_pressed(handler.A)
        if space_pressed and not getattr(self, "_space_was_pressed", False):
            print("[RubberNeckJoyStickHandler] SPACE press edge")
            if self.sub_controller is not None and hasattr(self.sub_controller, "toggle_relay"):
                self.sub_controller.toggle_relay()

        self._space_was_pressed = space_pressed
        return keys

    def handle_joy(self, handler: RubberNeckJoyStickProtocol):
        vx = 0.0
        vy = 0.0
        vth = 0.0
        keys: Set[str] = set()

        # 왼쪽 스틱 Y: 전/후진. 기존 테스트 기준 axes[1] < 0 = 전진.
        axis_y = self._axis_value(handler.AXIS_1_Y)
        if axis_y < -self._deadzone:
            vx = self._velocity_linear
            keys.add("w")
        elif axis_y > self._deadzone:
            vx = -self._velocity_linear
            keys.add("s")

        # 오른쪽 스틱 X 우선 회전. 없으면 왼쪽 스틱 X 보조 사용.
        axis_turn = self._axis_value(handler.AXIS_2_X)
        if abs(axis_turn) <= self._deadzone:
            axis_turn = self._axis_value(handler.AXIS_1_X)

        if axis_turn < -self._deadzone:
            vth = self._velocity_anguler
            keys.add("a")
        elif axis_turn > self._deadzone:
            vth = -self._velocity_anguler
            keys.add("d")

        keys |= self._buttons_to_keys(handler)

        if self.sub_controller is not None:
            self.sub_controller.move(keys=keys, vx=vx, vy=vy, vth=vth)

        if keys != self.last_keys:
            print(
                f"[RubberNeckJoyStickHandler] keys={sorted(keys) or '-'} "
                f"relay_latched='controller' "
                f"vx={vx:.2f} vy={vy:.2f} vth={vth:.2f} "
                f"linear={self._velocity_linear:.2f} angular={self._velocity_anguler:.2f}"
            )
            self.last_keys = set(keys)

        # LT/RT 포함, WASD 제외 모든 버튼은 릴레이로 사용하므로
        # 기존 속도 조절 기능은 여기서 비활성화한다.



def main():
    print("[remove_snow] starting")
    print(f"[remove_snow] current dir    = {CURRENT_DIR}")
    print(f"[remove_snow] robot id       = {ROBOT_INFO.get('id')}")
    print(f"[remove_snow] robot category = {ROBOT_INFO.get('category')}")
    print("[remove_snow] VIDEO_INFO     =", VIDEO_INFO)
    print("[remove_snow] FY_CONFIG      =", FY_CONFIG)
    print("[remove_snow] RELAY_PORT env =", os.getenv("RELAY_PORT"))
    print("[remove_snow] RELAY KEY      = SPACE toggle latch only")

    daemon = AdaptiveNetworkDaemon(
        robot_info=ROBOT_INFO,
        network="ketirtc",
        command="command",
        video_info=VIDEO_INFO,
        audio_info=AUDIO_INFO,
    )
    daemon.connect()

    sub_controller = SnowRobotSubController(robot_info=ROBOT_INFO, fy_config=FY_CONFIG)
    base_controller = SnowRobotBaseController(ROBOT_INFO, sub_controller=sub_controller)
    sub_controller.base_controller = base_controller

    joy_handler = RubberNeckJoyStickHandler(sub_controller=sub_controller)
    base_controller.joystick_message_handler.append(joy_handler)

    base_controller.connect()
    joy_handler.connect()

    print("[remove_snow] running. Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[remove_snow] Ctrl+C")
    finally:
        try:
            base_controller.disconnect()
        except Exception as e:
            print(f"[remove_snow] base_controller disconnect error: {e}")

        # JoyMessageHandler.disconnect()는 내부 thread 종료 플래그가 없어 join에서 막힐 수 있다.
        # 따라서 프로세스 종료 시 daemon thread 자연 종료에 맡긴다.

        try:
            if hasattr(daemon, "disconnect"):
                daemon.disconnect()
        except Exception as e:
            print(f"[remove_snow] daemon disconnect error: {e}")


if __name__ == "__main__":
    main()
