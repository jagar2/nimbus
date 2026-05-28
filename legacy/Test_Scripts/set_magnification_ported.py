"""Ported from set_magnification.py.

Old: Ill.StemMagnification = 6700, then mutate Stage.Position.{X,Y,Z,A,B}
deltas and Stage.GoTo(stageObj, axis).
New: set_stem_magnification(mag) + move_stage_by(dx, dy, dz, da, db).

Note: set_stem_magnification validates against ThemisMicroscope.STEM_MAGNIFICATIONS
(2500, 5000, 7100, 10000). The original 6700 is not in that table; 7100 is the
nearest valid value. Pass an explicit value from the table.
"""

from fourdstem_eds.microscopes.tfs.themis import ThemisMicroscope

HOST = "192.168.0.24"
PORT = 7001

mic = ThemisMicroscope.connect(HOST, PORT)

mic.set_stem_magnification(7100)
print("Magnification set:", 7100)

# Move stage (metres for linear axes, radians for tilt)
pos = mic.move_stage_by(dx=-50e-6, dy=100e-6)
print("Stage now at:", pos)
