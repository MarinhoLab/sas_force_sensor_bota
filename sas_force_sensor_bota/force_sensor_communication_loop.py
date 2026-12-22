#!/usr/bin/env python
"""
Copyright (C) 2020-2025 Murilo Marques Marinho (www.murilomarinho.info)
This program is free software: you can redistribute it and/or modify it under the terms of the GNU Lesser General Public
License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later
version.
This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied
warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Lesser General Public License for more details.
You should have received a copy of the GNU Lesser General Public License along with this program. If not,
see <https://www.gnu.org/licenses/>.
"""
import multiprocessing as mp
import multiprocessing.managers as mm
import time

import rclpy

from sas_force_sensor_bota.force_sensor_bota import ForceSensorBota
from sas_force_sensor_bota.shared_memory.client import ForceSensorSharedMemoryClient
from sas_force_sensor_bota.shared_memory.server import ForceSensorSharedMemoryServer


def communication_loop(run):
    rclpy.init()

    with ForceSensorBota() as fsb, mm.SharedMemoryManager() as smm:

        lock = mp.Lock()

        shared_memory_server = ForceSensorSharedMemoryServer(shared_memory_manager=smm, lock=lock)

        shared_memory_receiver_process = mp.Process(
            target=run,
            args=(shared_memory_server.get_shared_memory_receiver_initializer_args(), lock)
        )

        shared_memory_receiver_process.start()

        try:
            # Control loop
            while True:
                # If connection is open, update, handle q and qd
                if fsb.is_open():
                    frame = fsb.read()
                    if frame is not None:
                        f = frame.force
                        t = frame.torque
                        shared_memory_server.send_wrench(f + t)
                    #rclpy.spin_once(fsb)

                # Always send connection status
                shared_memory_server.send_is_open(fsb.is_open())

                # Check if shutdown signal was sent by receiver
                if shared_memory_server.get_shutdown_flag():
                    print('force_sensor_bota::__main__::Info::Server shutdown by client.')
                    break

        except Exception as e:
            print('force_sensor_bota::__main__::Error::' + str(e))
            # The window would go on showing the last reading as if it were current.
            shared_memory_server.send_shutdown_flag(True)
        except KeyboardInterrupt:
            print('force_sensor_bota::__main__::Info::Shutdown by CTRL+C.')
            shared_memory_server.send_shutdown_flag(True)
        shared_memory_receiver_process.join()

def run(shared_memory_info, lock):
    shared_memory_client = ForceSensorSharedMemoryClient(shared_memory_info, lock)

    try:
        while True:
            time.sleep(1)
            if shared_memory_client.is_open():
                print(shared_memory_client.get_wrench())
    except Exception as e:
        print("umirobot_main_window::run::Error::" + str(e))
    except KeyboardInterrupt:
        print("umirobot_main_window::run::Info::Interrupted by user.")

    shared_memory_client.send_shutdown_flag(True)
