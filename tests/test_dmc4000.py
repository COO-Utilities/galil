import pytest

from conftest import FailingClient, RecordingClient
from galil import DMC4000, AxisStatus, StopCode


@pytest.fixture
def controller():
    ctrl = DMC4000(log=False)
    ctrl._client = RecordingClient()
    return ctrl


def test_rejects_unknown_axis_letter():
    with pytest.raises(ValueError):
        DMC4000(axes=("A", "Z"), log=False)


def test_axis_commands_reject_axis_not_on_controller():
    ctrl = DMC4000(axes=("A", "B"), log=False)
    ctrl._client = RecordingClient()
    with pytest.raises(ValueError):
        ctrl.servo_here("C")
    assert ctrl._client.commands == []


# Commands sent


def test_move_absolute_sends_position_then_begin(controller):
    assert controller.move_absolute("B", -1200) is True
    assert controller._client.commands == ["PAB=-1200", "BGB"]


def test_move_relative_sends_distance_then_begin(controller):
    controller.move_relative("A", 500)
    assert controller._client.commands == ["PRA=500", "BGA"]


def test_jog_and_speed_update(controller):
    controller.jog("B", 3000)
    controller.set_jog_speed("B", -250)
    assert controller._client.commands == ["JGB=3000", "BGB", "JGB=-250"]


def test_motion_profile_defaults_deceleration_to_acceleration(controller):
    controller.set_motion_profile("C", 10000, 50000)
    assert controller._client.commands == ["SPC=10000", "ACC=50000", "DCC=50000"]


def test_position_limits(controller):
    controller.set_position_limits("B", -100, 100)
    assert controller._client.commands == ["BLB=-100", "FLB=100"]


def test_position_limits_reject_inverted_range(controller):
    with pytest.raises(ValueError):
        controller.set_position_limits("B", 100, -100)
    assert controller._client.commands == []


@pytest.mark.parametrize(
    ("method", "expected"),
    [("servo_here", "SHD"), ("motor_off", "MOD"), ("stop", "STD")],
)
def test_single_axis_commands(controller, method, expected):
    getattr(controller, method)("D")
    assert controller._client.commands == [expected]


def test_abort_keeps_programs_running(controller):
    controller.abort()
    assert controller._client.commands == ["AB1"]


def test_failed_begin_is_reported_and_stops_the_sequence(controller):
    controller._client = FailingClient("20 Begin not valid with motor off\r\n")
    assert controller.move_absolute("B", 10) is False
    assert controller._client.commands == ["PAB=10", "TC1"]


def test_send_commands_stops_at_first_failure(controller):
    controller._client = FailingClient()
    assert controller.send_commands(["MTB=2", "BRB=-1"]) is False
    assert controller._client.commands == ["MTB=2", "TC1"]


# State queries


def test_get_axis_state_parses_one_query(controller):
    controller._client.reply = " 100.0000 98.0000 100.0000 2.0000 -64.0000 0.5000 136.0000 4.0000 0.0000"
    state = controller.get_axis_state("B")
    assert controller._client.commands == ["MG _RPB,_TPB,_TDB,_TEB,_TVB,_TTB,_TSB,_SCB,_MOB"]
    assert state.reference_position == 100
    assert state.position == 98
    assert state.step_count == 100
    assert state.position_error == 2
    assert state.velocity == -64
    assert state.torque == 0.5
    assert state.stop_code is StopCode.STOPPED_BY_ST_COMMAND
    assert state.motor_off is False
    assert state.in_motion is True
    assert state.forward_limit_active is False
    assert state.reverse_limit_active is True


def test_get_axis_state_keeps_unknown_stop_code_as_int(controller):
    controller._client.reply = "0 0 0 0 0 0 47 250 1"
    state = controller.get_axis_state("A")
    assert state.stop_code == 250
    assert AxisStatus.MOTOR_OFF in state.status


@pytest.mark.parametrize("reply", ["1 2 3", "a b c d e f g h i", ""])
def test_get_axis_state_returns_none_on_bad_reply(controller, reply):
    controller._client.reply = reply
    assert controller.get_axis_state("A") is None


def test_get_controller_state_parses_safety_inputs(controller):
    controller._client.reply = " 0.0000 1.0000 0.0000 223.0000"
    state = controller.get_controller_state()
    assert controller._client.commands == ["MG _AB,_TA3,_TA0,_TI0"]
    assert state.abort_input_active is True
    assert state.elo_active is True
    assert state.amplifier_errors == 0
    assert state.input_state(6) is False
    assert state.input_state(1) is True


def test_get_controller_state_returns_none_when_query_fails(controller):
    controller._client = FailingClient()
    assert controller.get_controller_state() is None


# Programs


def test_download_and_execute_program(controller):
    assert controller.download_program("#AUTO\nEN\n") is True
    assert controller._client.program == "#AUTO\nEN\n"
    controller.execute_program("#setup", 1)
    assert controller._client.commands == ["XQ#setup,1"]


def test_download_program_reports_failure(controller):
    controller._client = FailingClient()
    assert controller.download_program("#AUTO\nEN\n") is False


def test_download_program_without_connection(controller):
    controller._client = None
    assert controller.download_program("EN") is False


@pytest.mark.parametrize(("reply", "running"), [("-1.0000", False), ("12.0000", True)])
def test_program_running_reads_thread_line(controller, reply, running):
    controller._client.reply = reply
    assert controller.program_running(2) is running
    assert controller._client.commands == ["MG _XQ2"]


def test_variables(controller):
    controller.set_variable("hbt", 0)
    controller._client.reply = " 3.0000 1.0000"
    assert controller.get_variables(["hbt", "wdtrip"]) == [3.0, 1.0]
    assert controller._client.commands == ["hbt=0", "MG hbt,wdtrip"]
