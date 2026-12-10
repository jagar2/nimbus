"""DEPLOYMENT.md says what the catalogue code does, with the code's own numbers.

``catalog/config.py`` is the source of truth for the variables and their
defaults, and the Dataerai backend for its limits; ``DEPLOYMENT.md`` follows
them. A person sets an instance up from that file alone, so a variable added
without a row, or a limit changed without the text, leaves them configuring
something that no longer exists. These tests read the numbers from the code
and look for them in the document, so they fail when the two part.
"""

from __future__ import annotations

import re
from pathlib import Path

from nimbus.catalog import config
from nimbus.catalog.backends import dataerai, dataerai_check, dataerai_http

DEPLOYMENT = Path(__file__).resolve().parent.parent / "DEPLOYMENT.md"


def _catalogue_rows() -> dict[str, str]:
    """The rows of DEPLOYMENT.md's table of ``NIMBUS_CATALOG_*`` variables, by variable."""
    rows = {}
    for line in DEPLOYMENT.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\|\s*`(NIMBUS_CATALOG_[A-Z_]+)`\s*\|(.*)\|\s*$", line)
        if m:
            rows[m.group(1)] = m.group(2)
    return rows


def _dataerai_part() -> str:
    """The text under DEPLOYMENT.md's heading on depositing into Dataerai, flattened."""
    text = DEPLOYMENT.read_text(encoding="utf-8")
    m = re.search(r"^### Depositing into Dataerai\n(.*?)(?=^### |\Z)", text, re.M | re.S)
    assert m, "DEPLOYMENT.md has no part '### Depositing into Dataerai'"
    return re.sub(r"\s+", " ", m.group(1))


def test_every_catalogue_variable_the_config_reads_has_a_row():
    """A variable ``config.py`` reads and the table leaves out is one nobody can find."""
    names = {value for key, value in vars(config).items()
             if key.endswith("_ENV_VAR") and isinstance(value, str)
             and value.startswith("NIMBUS_CATALOG_")}
    assert len(names) == 13, sorted(names)
    assert names - set(_catalogue_rows()) == set()


def test_the_table_gives_the_defaults_the_config_holds():
    """The defaults a person reads are the ones ``config.py`` applies."""
    rows = _catalogue_rows()
    assert config.DEFAULT_UPLOAD_MAX_BYTES is None
    assert re.search(r"Default: none", rows[config.UPLOAD_MAX_BYTES_ENV_VAR])
    assert f"Default: {config.DATAERAI_DEFAULT_DAEMON_MIN_BYTES}" in rows[
        config.DATAERAI_DAEMON_MIN_BYTES_ENV_VAR]
    low, high = config.DATAERAI_DAEMON_MIN_BYTES_RANGE
    assert f"from {low} to {high}" in rows[config.DATAERAI_DAEMON_MIN_BYTES_ENV_VAR]
    timeout = rows[config.DATAERAI_TIMEOUT_ENV_VAR]
    assert f"Default: {config.DATAERAI_DEFAULT_TIMEOUT_S:g}" in timeout
    low_s, high_s = config.DATAERAI_TIMEOUT_RANGE_S
    assert f"{low_s:g} to {high_s:g} seconds" in timeout
    assert f"Default: `{config.BACKEND_NAMES[0]}`" in rows[config.BACKEND_ENV_VAR]


def test_the_rows_of_personal_sign_in_give_the_switchs_values_and_the_files_default():
    """The two variables of personal sign-in: off unless ``1``, and where the projects file is."""
    rows = _catalogue_rows()
    switch = rows[config.DATAERAI_PERSONAL_SIGN_IN_ENV_VAR]
    assert "Default: unset" in switch and "any other value is refused" in switch
    for name in (config.PAT_ENV_VAR, *config.SDK_CREDENTIAL_ENV_VARS,
                 config.DATAERAI_PROJECT_ENV_VAR, config.DATAERAI_COLLECTION_ENV_VAR):
        assert f"`{name}`" in switch, name
    assert f"Default: `{config.DATAERAI_PROJECTS_FILE_NAME}` beside the user list" in rows[
        config.DATAERAI_PROJECTS_FILE_ENV_VAR]
    text = DEPLOYMENT.read_text(encoding="utf-8")
    assert re.search(r"^### Personal sign-in to Dataerai$", text, re.MULTILINE)


def test_the_dataerai_part_states_the_backends_limits():
    """The limits the part names are the backend's: its body size, its edge cut,
    the age at which an unfinished upload is cleared, and the check's collection."""
    part = _dataerai_part()
    assert f"larger than {dataerai_http.MAX_BODY_BYTES} bytes" in part
    assert f"past a record's {dataerai.EDGES_CUT_AT}th outgoing one" in part
    assert dataerai.DEAD_AFTER_S == 3600
    assert "at the latest an hour after it was begun" in part
    assert f"`{dataerai_check.PROBE_PREFIX}`" in part


def test_the_dataerai_part_says_each_step_in_the_order_a_site_takes_it():
    """Signing in before checking, checking before depositing: the order is the setup's."""
    text = DEPLOYMENT.read_text(encoding="utf-8")
    heads = re.findall(r"^#### (\d)\. ", text, re.M)
    assert heads == [str(n) for n in range(1, 8)]


def test_the_size_threshold_is_said_to_be_dataerais_and_not_kadis():
    """A review found the row promising a Kadi site what only a Dataerai deposit does.

    ``deposit_run`` hands the threshold to a Dataerai deposit only
    (``tests/test_storage.py`` holds that behaviour); the row must say so,
    or a Kadi site sets the variable and waits for references that never come.
    """
    import inspect

    from nimbus.runs import storage

    row = _catalogue_rows()[config.UPLOAD_MAX_BYTES_ENV_VAR]
    assert row.strip().startswith("Dataerai: a payload at or above this many bytes is referenced")
    assert "the Kadi backend checks it and applies no threshold" in row
    assert "uploading every payload whatever its size" in row
    assert "refuses either configuration" in row
    assert not re.search(r"(?i)kadi[^.;|]*\bis referenced", row)
    # The sentence is true of the code for as long as this is the one place
    # a threshold is taken, and it is taken for Dataerai alone.
    source = inspect.getsource(storage.deposit_run)
    assert source.count("threshold = config") == 1
    assert re.search(r'if config\.backend == "dataerai":\s+threshold = config', source)


def test_every_sign_in_command_the_guide_gives_names_the_server():
    """``dataerai auth login`` alone signs in to Dataerai's development server (measured).

    Every place DEPLOYMENT.md gives the command to run carries
    ``--server "$NIMBUS_CATALOG_HOST"``; the places that only speak of the
    command (what it stores, what it does without the option) are the few
    listed, so a new bare instruction fails here.
    """
    text = re.sub(r"\s+", " ", DEPLOYMENT.read_text(encoding="utf-8"))
    spoken_of = ("` stored on this PC", "`) to this host as the token's user",
                 "` signs in to Dataerai's own")
    commands = 0
    for m in re.finditer(r"dataerai auth login", text):
        after = text[m.end():m.end() + 80]
        if re.match(r'( --pat-stdin)? --server "\$NIMBUS_CATALOG_HOST"`', after):
            commands += 1
            continue
        assert after.startswith(spoken_of), after
    assert commands >= 3
    assert "Dataerai's own development server" in text


def test_the_live_module_asks_for_no_switch_that_would_turn_verification_off():
    """A variable the backend refuses is not one its live test may name or pass on."""
    live = (Path(__file__).resolve().parent / "test_dataerai_live.py").read_text(encoding="utf-8")
    assert "NIMBUS_E2E_DATAERAI_INSECURE" not in live
    assert not re.search(r"setenv\([^)]*INSECURE", live)
