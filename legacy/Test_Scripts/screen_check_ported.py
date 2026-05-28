"""Ported from screen_check.py.

Old: camera_object.MainScreen = 2 (screen up = 2, down = 3, 1 = mid-move),
reading/writing the COM property directly.
New: screen_up() / screen_down() / get_screen_position(); the latter returns a
ScreenPosition enum (UP / DOWN / MOVING / UNKNOWN).

Note: SAFETY.md lists the raw Camera.MainScreen setter as a DO-NOT-TOUCH item
(phosphor damage at high beam current). The server-side screen_up/down handlers
are the supported path; the public API never exposes the raw setter.
"""

from fourdstem_eds.microscopes.tfs.themis import ThemisMicroscope

HOST = "192.168.0.24"
PORT = 7001

mic = ThemisMicroscope.connect(HOST, PORT)
print("Screen position:", mic.get_screen_position())
mic.screen_up()
print("Screen position after raise:", mic.get_screen_position())
