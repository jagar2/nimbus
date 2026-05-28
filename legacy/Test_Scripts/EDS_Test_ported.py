"""Ported from EDS_Test.py.

Old: TIA.XrayServer() + AcquisitionManager, build an 'EDX Window' display,
set EDS.AcquireMode/DwellTime, LinkSignal('EDX'), AcquireSet(pos, NumSecs),
read pr1.Data.Array.
New: acquire_eds(beam_position, dwell, dispersion_index, spot_size) returns a
typed EDSSpectrum (counts + dispersion_ev). The XrayServer setup, display
window and signal linking are all handled server-side.
"""

from fourdstem_eds.microscopes.tfs.themis import ThemisMicroscope

HOST = "192.168.0.24"
PORT = 7001

mic = ThemisMicroscope.connect(HOST, PORT)
spectrum = mic.acquire_eds(beam_position=(0.0, 0.0), dwell=1.0)
print("EDS counts:", spectrum.counts)
print("Dispersion (eV/channel):", spectrum.dispersion_ev)
