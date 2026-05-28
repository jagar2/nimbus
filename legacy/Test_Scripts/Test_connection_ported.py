"""Ported from Test_connection.py.

Old: raw ZMQ REQ socket + pickle, hand-sending {'type': 'get_stage_pos'}.
New: ThemisMicroscope.connect() wraps the ZMQ transport; get_stage_position()
returns a typed StagePosition (x, y, z in m; alpha, beta in rad).
"""

from fourdstem_eds.microscopes.tfs.themis import ThemisMicroscope

HOST = "192.168.0.24"
PORT = 7001

mic = ThemisMicroscope.connect(HOST, PORT)
pos = mic.get_stage_position()
print(pos)
