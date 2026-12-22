# Copyright (c) 2026 Murilo Marques Marinho
#
#    This file is part of sas_force_sensor_bota.
#
#    sas_force_sensor_bota is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Lesser General Public License as published by
#    the Free Software Foundation, either version 3 of the License, or
#    (at your option) any later version.
#
#    sas_force_sensor_bota is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Lesser General Public License for more details.
#
#    You should have received a copy of the GNU Lesser General Public License
#    along with sas_force_sensor_bota.  If not, see <https://www.gnu.org/licenses/>.
"""Tests of the force sensor's node with a fake driver, so that they need no sensor."""

import functools
import importlib
import multiprocessing as mp
import sys
import time
import types

import pytest
import rclpy
from ament_index_python.packages import get_package_share_directory
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.utilities import try_shutdown
from sas_force_sensor_bota.sas_force_sensor_client import ForceSensorClient
from sas_force_sensor_bota.shared_memory.client import ForceSensorSharedMemoryClient

TIMEOUT = 15.0
WRENCH = [1.0, -2.0, 3.0, -4.0, 5.0, -6.0]


class FakeBotaDriver:
    """Has the methods of bota_driver.BotaDriver that the node calls."""

    created: list["FakeBotaDriver"] = []
    results: dict[str, bool] = {}
    readings_before_failure: float = float("inf")

    def __init__(self, configuration_file_path):
        self.configuration_file_path = configuration_file_path
        self.calls = []
        self.readings = 0
        self.created.append(self)

    def __getattr__(self, name):
        if name not in ("configure", "tare", "activate", "deactivate", "shutdown"):
            raise AttributeError(name)

        def call():
            self.calls.append(name)
            return self.results.get(name, True)
        return call

    def read_frame(self):
        self.readings += 1
        if self.readings > self.readings_before_failure:
            raise RuntimeError("The sensor is gone.")
        return types.SimpleNamespace(force=WRENCH[:3], torque=WRENCH[3:])


@pytest.fixture
def bota(monkeypatch):
    """Provide the node's modules, imported with the fake driver."""
    monkeypatch.setattr(FakeBotaDriver, "created", [])
    monkeypatch.setattr(FakeBotaDriver, "results", {})
    driver_module = types.ModuleType("bota_driver")
    driver_module.__dict__.update(BotaDriver=FakeBotaDriver, BotaFrame=types.SimpleNamespace)
    monkeypatch.setitem(sys.modules, "bota_driver", driver_module)
    for name in ("force_sensor_bota", "force_sensor_communication_loop"):
        monkeypatch.delitem(sys.modules, f"sas_force_sensor_bota.{name}", raising=False)
    yield types.SimpleNamespace(
        node=importlib.import_module("sas_force_sensor_bota.force_sensor_bota"),
        loop=importlib.import_module("sas_force_sensor_bota.force_sensor_communication_loop"))
    try_shutdown()


def init_with(**parameters):
    """Initialize ROS as a launch file does it, with these parameters."""
    rclpy.init(args=["--ros-args"] + [a for name, value in parameters.items() for a in ("-p", f"{name}:={value}")])


def test_publishes_the_readings(bota):
    init_with(topic_name="/test_bota_sensor", sampling_time=0.001)
    client_node = Node("test_bota_client")
    client = ForceSensorClient(client_node, "/test_bota_sensor")
    assert not client.is_enabled()
    with pytest.raises(Exception, match="not initialised"):
        client.get_wrench()

    with bota.node.ForceSensorBota() as sensor:
        assert sensor.is_open()
        deadline = time.monotonic() + TIMEOUT
        while not client.is_enabled() and time.monotonic() < deadline:
            frame = sensor.read()
            assert frame.force + frame.torque == WRENCH
            try:
                rclpy.spin_once(client_node, timeout_sec=0.01)
            except (KeyboardInterrupt, ExternalShutdownException):
                pass
    assert list(client.get_wrench()) == WRENCH

    driver, = FakeBotaDriver.created
    assert driver.calls == ["configure", "tare", "activate", "deactivate", "shutdown"]


@pytest.mark.parametrize("step", ["configure", "tare", "activate"])
def test_refuses_to_start_without_a_working_sensor(bota, step):
    init_with()
    FakeBotaDriver.results[step] = False
    with pytest.raises(RuntimeError, match=f"Failed to {step}"):
        bota.node.ForceSensorBota()
    assert FakeBotaDriver.created[0].calls[-1] == step


@pytest.mark.parametrize("given, expected", [
    (None, "{share}/config/bota_binary_gen0.json"),
    ("ethercat_gen0.json", "{share}/config/ethercat_gen0.json"),
    ("/somewhere/else.json", "/somewhere/else.json"),
])
def test_finds_the_configuration_of_the_driver(bota, given, expected):
    init_with(**({} if given is None else {"configuration_file_path": given}))
    with bota.node.ForceSensorBota():
        pass
    share = get_package_share_directory("sas_force_sensor_bota")
    assert FakeBotaDriver.created[0].configuration_file_path == expected.format(share=share)


def _window(events, shared_memory_info, lock, *, closes_itself):
    """Stand in for the window, which runs in another process: report what it sees."""
    client = ForceSensorSharedMemoryClient(shared_memory_info, lock)
    deadline = time.monotonic() + TIMEOUT / 3
    while not client.is_open() and time.monotonic() < deadline:
        time.sleep(0.001)
    events.put(client.get_wrench())
    while not closes_itself and not client.get_shutdown_flag() and time.monotonic() < deadline:
        time.sleep(0.001)
    events.put(client.get_shutdown_flag())
    client.send_shutdown_flag(True)


def test_ends_when_the_window_is_closed(bota):
    events = mp.Queue()
    bota.loop.communication_loop(functools.partial(_window, events, closes_itself=True))
    assert events.get(timeout=TIMEOUT) == WRENCH
    assert FakeBotaDriver.created[0].calls[-2:] == ["deactivate", "shutdown"]


def test_closes_the_window_when_the_sensor_fails(bota, monkeypatch):
    # Otherwise the window goes on showing the last values as if they were current
    monkeypatch.setattr(FakeBotaDriver, "readings_before_failure", 3)
    events = mp.Queue()
    bota.loop.communication_loop(functools.partial(_window, events, closes_itself=False))
    assert events.get(timeout=TIMEOUT) == WRENCH
    assert events.get(timeout=TIMEOUT) is True, "The window was not told to close"
    assert FakeBotaDriver.created[0].calls[-2:] == ["deactivate", "shutdown"]
