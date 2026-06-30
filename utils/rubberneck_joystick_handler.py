from gerri.interface.joy_handler.core.joystick_handler import JoyMessageHandler
from gerri.interface.joy_handler.protocols.rubbber_neck_joystick import RubberNeckJoyStickProtocol
from typing import TYPE_CHECKING, Set

if TYPE_CHECKING:
    from snow_robot_sub_controller import SnowRobotSubController

BUTTONS = {
    "A": 0, "B": 1, "X": 2, "Y": 3,
    "LB": 4, "RB": 5, "NONE_BUTTON1": 6, "NONE_BUTTON2": 7,
    "BACK": 8, "START": 9, "C1": 10, "C2": 11,
    "FORWARD": 12, "BACKWARD": 13, "LEFT": 14, "RIGHT": 15
}

AXES = {
    "AXIS_1_X": 0, "AXIS_1_Y": 1, "AXIS_2_X": 2, "AXIS_2_Y": 3,
    "LT": 4, "RT": 5,
}


class RubberNeckJoyStickHandler(JoyMessageHandler):
    """RubberNeck joystick handler.

    - W/A/S/D 이동은 기존대로 모터 제어.
    - Space는 RubberNeck에서 A button b[0]으로 들어온다.
    - Space를 한 번 누르면 relay ON 유지.
    - Space를 다시 누르면 relay OFF 유지.
    - 주행 입력은 relay 상태를 절대 바꾸지 않는다.
    """

    def __init__(self, sub_controller=None):
        super().__init__(buttons=BUTTONS, axes=AXES, freq=0.05, psudo_release_event=True)
        self.sub_controller: SnowRobotSubController = sub_controller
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
    def _pressed(button) -> bool:
        try:
            return bool(button.is_pressed())
        except Exception:
            return False

    def _buttons_to_keys(self, handler: RubberNeckJoyStickProtocol) -> Set[str]:
        keys: Set[str] = set()

        # 기존 이동 버튼
        if self._pressed(handler.FORWARD):
            keys.add("w")
        if self._pressed(handler.BACKWARD):
            keys.add("s")
        if self._pressed(handler.LEFT):
            keys.add("a")
        if self._pressed(handler.RIGHT):
            keys.add("d")

        # Space = A button b[0]
        space_pressed = self._pressed(handler.A)
        if space_pressed and not self._space_was_pressed:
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

        axis_y = self._axis_value(handler.AXIS_1_Y)
        if axis_y < -self._deadzone:
            vx = self._velocity_linear
            keys.add("w")
        elif axis_y > self._deadzone:
            vx = -self._velocity_linear
            keys.add("s")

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
                f"vx={vx:.2f} vy={vy:.2f} vth={vth:.2f}"
            )
            self.last_keys = set(keys)
