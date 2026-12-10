"""The mock demos of the Dataerai backend run, end to end, and still show what they say.

``demos/dataerai/`` holds two scripts that run the real ``nimbus`` commands in
child processes against the suite's stand-ins and print what happened, and a
committed transcript of each. A demo checks itself as it goes (a command that
ends with another status than the step expects, or an output that lost the
line the step is about, fails it), so here each is run once as a person runs
it and must end with status 0, say the lines a reader comes for, show no
token, leave nothing behind, and still have the steps its committed
transcript has.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from .acceptance.outside import PYTHON, REPO, shows_secret

DEMOS = REPO / "demos" / "dataerai"

#: Each demo, the tokens it makes up, and lines its output must hold.
CASES = {
    "shared_credential": (
        ["drai_MADE-UP-demo-token-of-the-shared-account-0000"],
        [
            "$ nimbus check-catalog --places",
            "Every assumption held.",
            '"record_type": "stem_imaging"',
            '"record_type": "eds"',
            '"metadata.nimbus_identifier": "fkf-tio2-20260808-01-r',
            "# requests that write, sent to the instance by that command: 0",
            "ConnectionRefusedError: Connection refused",
            "# the link to the instance is restored",
            "you sent Bearer <the token>",
        ],
    ),
    "personal_sign_in": (
        [
            "drai_MADE-UP-demo-token-of-ada-1111-not-a-secret",
            "drai_MADE-UP-demo-token-of-bob-2222-not-a-secret",
            "drai_MADE-UP-demo-token-of-the-shared-account-0000",
            "MADE-UP-demo-refresh-token-of-ada-3333",
        ],
        [
            "$ nimbus login username=ada walltime=1h project=battery",
            "First Dataerai sign-in of nimbus user 'ada'",
            "sign-out → scheduled for the end of the booking",
            "the binding holds",
            '"deposited_by": "ada"',
            "the account Bob Burnell (22222222-bbbb-4bbb-8bbb-222222222222)",
            '"GET /api/me/  (Bob\'s token)"',
            "nimbus deposit <run> --project <name>",
            "as --project says; the manifest named none, and records it from now on",
            "the run's manifest already names the Dataerai place",
            "NIMBUS_CATALOG_PAT: is set while NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN is 1",
            "ada: signed out of Dataerai on this PC",
            "FAILED: PersonalSignInError: nobody is logged in",
            "# this machine's real systemctl, after the demo",
        ],
    ),
}


def _steps(markdown: str) -> list[str]:
    return [line for line in markdown.splitlines() if line.startswith("## ")]


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_demo_runs_and_shows_what_its_transcript_shows(name: str, tmp_path: Path):
    tokens, lines = CASES[name]
    fresh = tmp_path / f"{name}.md"
    done = subprocess.run(
        [PYTHON, str(DEMOS / f"{name}.py"), "--transcript", str(fresh)],
        cwd=str(REPO), capture_output=True, text=True, timeout=300, check=False)
    said = done.stdout + done.stderr
    assert done.returncode == 0, said
    assert done.stdout.rstrip().endswith("Demo complete."), said
    for line in lines:
        assert line in done.stdout, f"the demo no longer says {line!r}:\n{said}"
    for token in tokens:
        assert shows_secret(said + fresh.read_text(encoding="utf-8"), token) == []

    # Nothing is left: the folder it worked in is gone, and it said it looked.
    (root,) = re.findall(r"^# (/\S+) is removed$", done.stdout, re.MULTILINE)
    assert not Path(root).exists()
    assert "# no process of the demo is running" in done.stdout

    # The committed transcript is a run of this script: the same steps, in the same order.
    committed = (DEMOS / f"{name}.md").read_text(encoding="utf-8")
    assert _steps(committed) == _steps(fresh.read_text(encoding="utf-8"))
    assert len(_steps(committed)) >= 10
