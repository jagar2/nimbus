"""The catalog seam: records built by walking the tree, and a swappable backend.

Everything here runs with no instance and no network — which is the point of
the backend protocol, not a limitation of the tests.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.catalog import (
    CatalogBackend,
    CatalogConfig,
    CatalogRecord,
    MemoryCatalog,
    PAT_ENV_VAR,
    extras_from_tree,
    make_identifier,
    record_from_tree,
    term_iri_for,
)
from nimbus.metadata.conventions import CATALOG_IDENTIFIER_MAX_LEN
from nimbus.metadata.sample import StaticSampleSource
from nimbus.metadata.snapshot import acquisition_snapshot
from nimbus.microscopes.mock import MockMicroscope
from nimbus.nxem import build_nxem_tree

SAMPLE = "fkf-tio2-20260808-01"


def _tree():
    source = StaticSampleSource(
        {SAMPLE: {"atom_types": "Ti,O", "preparation_date": "2026-08-08T09:00:00+00:00"}}
    )
    mic = MockMicroscope(rng=np.random.default_rng(0))
    snap = acquisition_snapshot(mic, sample_id=SAMPLE, sample_source=source)
    return build_nxem_tree(snap, haadf=mic.acquire_haadf(3e-6, (16, 16)))


# --- built by walking, not by a field list -------------------------------


def test_extras_are_derived_from_the_tree_not_a_hand_written_list():
    """A hand-written list is a second source of truth that drifts.

    Kadi will not catch a field that silently stopped being emitted — it
    accepts any extras structure without complaint — so the record has to come
    from the tree that was actually written.
    """
    tree = _tree()
    extras = extras_from_tree(tree)
    assert "entry.definition" in extras
    assert "entry.sample.atom_types" in extras

    # Remove a field from the tree and it disappears from the record too.
    del tree.get("/entry/sample").children["atom_types"]
    assert "entry.sample.atom_types" not in extras_from_tree(tree)


def test_units_travel_with_the_values():
    tree = _tree()
    extras = extras_from_tree(tree)
    voltage = extras.get(
        "entry.measurement.instrument.ebeam_column.electron_source.voltage"
    )
    assert voltage is not None and voltage["unit"] == "V"


def test_bulk_arrays_stay_out_of_the_record():
    """A catalog record is for finding things; a HAADF frame is not a search
    term. The record points at the file that holds them."""
    extras = extras_from_tree(_tree())
    assert not any(k.endswith(".real") for k in extras), "image data leaked in"


# --- term_iri ------------------------------------------------------------


def test_nxem_fields_carry_a_concept_iri():
    """The only thing making these records interpretable outside this instance.

    With no schema-aware catalog in the stack, bare strings are readable only
    by this lab.
    """
    iri = term_iri_for("/entry/sample/atom_types")
    assert iri is not None and iri.endswith("#entry-sample-atom_types")
    assert "classes/applications/NXem" in iri, "must point at the ratified location"


def test_our_own_fields_get_no_iri_rather_than_a_fake_one():
    """NXcollection contents are deliberately ours. An IRI that resolves to
    nothing would be worse than admitting there is not one."""
    assert term_iri_for("/entry/nimbus/conventions_version") is None
    assert term_iri_for("/entry/nimbus_discontinuity/resumed") is None


# --- identity ------------------------------------------------------------


def test_the_identifier_is_deterministic():
    """Repackaging must update in place, not create a second record."""
    first = make_identifier(SAMPLE, "run-20260810T142550-9f2c1a")
    second = make_identifier(SAMPLE, "run-20260810T142550-9f2c1a")
    assert first == second


def test_runs_in_the_same_minute_do_not_collide():
    """The bug truncation caused.

    A run id is run-<timestamp>-<random>. Cutting it to the available budget
    dropped the seconds *and* the random suffix, so two runs started in the
    same minute produced one identifier and the second silently overwrote the
    first.
    """
    a = make_identifier(SAMPLE, "run-20260810T142550-9f2c1a")
    b = make_identifier(SAMPLE, "run-20260810T142559-3d81ee")
    assert a != b


def test_identifiers_fit_the_backend_limit():
    long_sample = "fkf-steel-20261231-99-g2-l1"
    identifier = make_identifier(long_sample, "run-20260810T142550-9f2c1a")
    assert len(identifier) <= CATALOG_IDENTIFIER_MAX_LEN


def test_the_sample_id_is_never_mangled():
    """It is the join key to the ELN; truncating it breaks the whole design."""
    identifier = make_identifier(SAMPLE, "run-20260810T142550-9f2c1a")
    assert identifier.startswith(SAMPLE)


def test_no_dangling_hyphen():
    """Legal, but two ids differing only by one look identical at a glance."""
    assert not make_identifier(SAMPLE, "run-2026---").endswith("-")


def test_a_malformed_sample_id_is_rejected():
    with pytest.raises(ValueError):
        make_identifier("NOT VALID", "run-1")


# --- the backend seam ----------------------------------------------------


def test_memory_backend_satisfies_the_protocol():
    assert isinstance(MemoryCatalog(), CatalogBackend)


def test_upsert_updates_rather_than_duplicates():
    """Repackaging a run after a schema fix must not leave two records both
    claiming to describe the same acquisition."""
    catalog = MemoryCatalog()
    record = record_from_tree(_tree(), sample_id=SAMPLE, run_id="run-1")
    catalog.upsert(record)
    catalog.upsert(record)
    assert len(catalog.records) == 1
    assert catalog.writes == [record.identifier, record.identifier]


def test_lookup_is_by_identifier_never_by_a_numeric_id():
    """Nothing may key off a backend id — that is what keeps the host
    swappable."""
    catalog = MemoryCatalog()
    record = record_from_tree(_tree(), sample_id=SAMPLE, run_id="run-1")
    catalog.upsert(record)
    assert catalog.get(record.identifier) is record
    assert catalog.get("nonexistent") is None


def test_parent_links_build_the_provenance_chain():
    record = record_from_tree(
        _tree(), sample_id=SAMPLE, run_id="run-1", parent_id="fkf-tio2-20260808-01"
    )
    assert ("parent", "fkf-tio2-20260808-01") in record.links


def test_a_record_carries_its_sample_and_the_experiment_that_made_it():
    """A backend that files by sample, or types by technique, reads them here, not from the identifier."""
    record = record_from_tree(_tree(), sample_id=SAMPLE, run_id="run-1", experiment="eds_map")
    assert (record.sample_id, record.experiment) == (SAMPLE, "eds_map")
    assert record_from_tree(_tree(), sample_id=SAMPLE).experiment is None


def test_a_record_built_by_hand_is_of_no_sample_and_no_experiment():
    from nimbus.catalog import CatalogRecord

    record = CatalogRecord(identifier="x", title="t", record_type="experiment")
    assert (record.sample_id, record.experiment) == (None, None)


def test_a_top_level_sample_gets_no_parent_link():
    """NXem writes the literal string 'None' for a sample with no parent;
    that must not become an edge to a record called 'None'."""
    record = record_from_tree(
        _tree(), sample_id=SAMPLE, run_id="run-1", parent_id="None"
    )
    assert record.links == []


def test_the_record_module_imports_no_catalog_client():
    """CatalogRecord is pure data: no kadi_apy, no HTTP.

    Checked against the parsed imports rather than the file text — the module
    docstring *mentions* Kadi to explain why it is absent, and a substring
    search cannot tell an explanation from a dependency.
    """
    import ast
    import pathlib

    import nimbus.catalog.record as record_module

    tree = ast.parse(pathlib.Path(record_module.__file__).read_text())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])

    forbidden = {"kadi_apy", "kadi", "requests", "httpx", "urllib3"}
    assert not (imported & forbidden), f"record.py imports {imported & forbidden}"


# --- config --------------------------------------------------------------


def test_the_token_comes_from_the_environment(monkeypatch):
    config = CatalogConfig(host="https://kadi.example")
    monkeypatch.delenv(PAT_ENV_VAR, raising=False)
    with pytest.raises(RuntimeError, match=PAT_ENV_VAR):
        _ = config.token
    monkeypatch.setenv(PAT_ENV_VAR, "secret-value")
    assert config.token == "secret-value"


def test_no_token_is_stored_on_the_config_object(monkeypatch):
    """So a config can be logged or repr'd without leaking the credential."""
    monkeypatch.setenv(PAT_ENV_VAR, "secret-value")
    config = CatalogConfig(host="https://kadi.example")
    assert "secret-value" not in repr(config)


def test_no_credential_appears_in_the_source():
    import pathlib

    import nimbus.catalog.config as config_module

    source = pathlib.Path(config_module.__file__).read_text()
    assert 'PAT = "' not in source
    assert "token = \"" not in source


def test_nothing_is_externalised_until_a_threshold_is_configured():
    """MinIO does not exist yet. Guessing a threshold would either upload
    something that should be external or externalise something that could
    simply have been uploaded."""
    config = CatalogConfig(host="https://kadi.example")
    assert config.upload_max_bytes is None
    assert config.is_external(10**12) is False


def test_the_threshold_applies_once_configured():
    config = CatalogConfig(host="https://kadi.example", upload_max_bytes=1_000_000)
    assert config.is_external(999_999) is False
    assert config.is_external(1_000_000) is True


# --- imaging mode: ours, because NXem has no term for it -----------------


def test_imaging_mode_is_recorded_without_a_fabricated_concept_iri():
    """NXem has no imaging-mode field.

    Checked against the ratified definition and against NXem_optical_system's
    fifteen fields: none describes a mode, because NXem expects TEM-vs-STEM to
    be inferred from which components are configured. That inference is not
    available to a reader of the file, so we record it — under our own
    collection, where it correctly gets no term_iri.
    """
    extras = extras_from_tree(_tree())
    assert "entry.nimbus.imaging_mode" in extras
    assert "term_iri" not in extras["entry.nimbus.imaging_mode"]
    assert term_iri_for("/entry/nimbus/imaging_mode") is None


def test_mode_is_not_written_under_optics_where_it_would_get_a_dangling_iri():
    """The tempting placement, and the wrong one.

    Anything under `optics` is minted an NXem concept IRI. For a concept NXem
    does not define, that IRI resolves to nothing — worse than admitting there
    is not one.
    """
    extras = extras_from_tree(_tree())
    optics_modes = [k for k in extras
                    if k.endswith(("optics.imaging_mode", "optics.function_mode"))]
    assert optics_modes == [], f"mode leaked into optics: {optics_modes}"


def test_function_mode_is_stored_by_name_not_index():
    """The index is mode-dependent and therefore meaningless alone.

    On JEOL, GetFunctionMode() returns 0 for MAG in TEM and 0 for Align in
    STEM. Storing the integer would record something no reader can decode.
    """
    extras = extras_from_tree(_tree())
    value = extras["entry.nimbus.function_mode"]["value"]
    assert isinstance(value, str), f"expected a name, got {value!r}"


def test_camera_length_travels_with_the_mode_that_makes_it_meaningful():
    """camera_length still reads in TEM, where it means nothing.

    The pair is the point: neither field is useful without the other.
    """
    extras = extras_from_tree(_tree())
    assert "entry.measurement.event.instrument.optics.camera_length" in extras
    assert extras["entry.nimbus.imaging_mode"]["value"] in ("TEM", "STEM")


# --- the optional extra -----------------------------------------------------


def test_kadi_absent_names_the_extra_to_install(monkeypatch):
    """A bare ModuleNotFoundError mid-session is a puzzle; an install line is
    an instruction. Same rule as the analysis and companion extras.

    Verified before kadi-apy was installed on this machine and pinned here so
    it stays true once it is — the failure only appears on a host without it,
    which is exactly the host least able to debug it.
    """
    import builtins

    import pytest

    from nimbus.catalog import CatalogConfig, KadiCatalog

    real_import = builtins.__import__

    def _no_kadi(name, *args, **kwargs):
        if name == "kadi_apy" or name.startswith("kadi_apy."):
            raise ImportError("No module named 'kadi_apy'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_kadi)

    catalog = KadiCatalog(CatalogConfig(host="https://kadi.invalid"))
    with pytest.raises(ImportError) as excinfo:
        catalog.manager

    message = str(excinfo.value)
    assert "nimbus[catalog]" in message, "the message must name the extra"
    assert "Depositing to Kadi4Mat" in message, "and what was being attempted"


def test_constructing_a_catalog_needs_neither_token_nor_network():
    """A run that ends up not depositing must not have required credentials to
    get that far — the manager is built on first use, not at construction."""
    from nimbus.catalog import CatalogConfig, KadiCatalog

    KadiCatalog(CatalogConfig(host="https://kadi.invalid"))


# --- choosing the backend, and Dataerai's configuration ------------------------

_PROJECT = "4d2a9c1e-0b3f-4e6a-8c7d-1e2f3a4b5c6d"
_COLLECTION = "7e6d5c4b-3a2f-4e1d-9c8b-7a6f5e4d3c2b"


def _dataerai_env(monkeypatch, **changes):
    """Configured for Dataerai at a loopback host, with ``changes`` (``None`` unsets)."""
    from nimbus.catalog import config as c

    values = {
        c.BACKEND_ENV_VAR: "dataerai",
        c.HOST_ENV_VAR: "http://127.0.0.1:8000",
        c.DATAERAI_PROJECT_ENV_VAR: _PROJECT,
        c.DATAERAI_COLLECTION_ENV_VAR: _COLLECTION,
    }
    values.update(changes)
    for name, value in values.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


def test_a_kadi_deployment_that_sets_nothing_new_reads_what_it_read_before(monkeypatch):
    """The second backend may not change the first: same host, no threshold, kadi."""
    from nimbus.catalog.config import HOST_ENV_VAR, INSECURE_ENV_VAR

    monkeypatch.setenv(HOST_ENV_VAR, "kadi.example.org/not-even-a-url")
    monkeypatch.setenv(INSECURE_ENV_VAR, "1")
    config = CatalogConfig.from_env()

    assert config.backend == "kadi"
    assert config.host == "kadi.example.org/not-even-a-url", "Kadi's host is not validated"
    assert config.insecure is True, "Kadi keeps its demonstration switch"
    assert config.upload_max_bytes is None
    assert config.dataerai_project is None and config.dataerai_collection is None


@pytest.mark.parametrize("value", ["", "kadi"])
def test_an_empty_or_kadi_backend_is_kadi(monkeypatch, value):
    from nimbus.catalog.config import BACKEND_ENV_VAR, HOST_ENV_VAR

    monkeypatch.setenv(HOST_ENV_VAR, "https://kadi.invalid")
    monkeypatch.setenv(BACKEND_ENV_VAR, value)
    assert CatalogConfig.from_env().backend == "kadi"


@pytest.mark.parametrize("value", ["Dataerai", "KADI", " dataerai", "datarai", "openbis"])
def test_a_backend_nimbus_does_not_know_is_refused_not_guessed(monkeypatch, value):
    """A typo must not route a run to the other catalogue, so matching is exact."""
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import BACKEND_ENV_VAR, HOST_ENV_VAR

    monkeypatch.setenv(HOST_ENV_VAR, "https://kadi.invalid")
    monkeypatch.setenv(BACKEND_ENV_VAR, value)
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    message = str(excinfo.value)
    assert excinfo.value.variable == BACKEND_ENV_VAR
    assert BACKEND_ENV_VAR in message and value.strip() in message
    assert "'kadi'" in message and "'dataerai'" in message


def test_no_host_is_no_catalogue_whatever_the_backend_says(monkeypatch):
    """A stray backend setting cannot make a lab without a catalogue fail."""
    from nimbus.catalog.config import BACKEND_ENV_VAR, HOST_ENV_VAR

    monkeypatch.delenv(HOST_ENV_VAR, raising=False)
    for value in ("dataerai", "openbis"):
        monkeypatch.setenv(BACKEND_ENV_VAR, value)
        assert CatalogConfig.from_env() is None


def test_dataerai_defaults(monkeypatch):
    """No size threshold (D6: always upload, report what the storage refuses); 30 s is a wait."""
    _dataerai_env(monkeypatch)
    config = CatalogConfig.from_env()
    assert config.backend == "dataerai"
    assert config.upload_max_bytes is None
    assert not any(config.is_external(size) for size in (1, 4 * 1024**3, 2**62))
    assert config.timeout_s == 30.0
    assert config.insecure is False
    assert config.dataerai_project == _PROJECT
    assert config.require_dataerai_place() == (_PROJECT, _COLLECTION)


def test_dataerai_uuids_are_kept_lower_case(monkeypatch):
    from nimbus.catalog.config import DATAERAI_PROJECT_ENV_VAR

    _dataerai_env(monkeypatch, **{DATAERAI_PROJECT_ENV_VAR: _PROJECT.upper()})
    assert CatalogConfig.from_env().dataerai_project == _PROJECT


@pytest.mark.parametrize("host", [
    "https://dataerai.example.org",
    "https://dataerai.example.org/",
    "https://dataerai.example.org:8443",
    "http://127.0.0.1:8000",
    "http://127.9.9.9",
    "http://localhost:8000",
    "http://LOCALHOST",
    "http://[::1]:8000",
])
def test_a_dataerai_host_of_the_documented_shape_is_accepted(monkeypatch, host):
    _dataerai_env(monkeypatch, NIMBUS_CATALOG_HOST=host)
    assert CatalogConfig.from_env().host == host


@pytest.mark.parametrize("host", [
    "dataerai.example.org",
    "127.0.0.1:8000",
    "ftp://dataerai.example.org",
    "https://user:pw@dataerai.example.org",
    "https://user@dataerai.example.org",
    "https://dataerai.example.org/?a=1",
    "https://dataerai.example.org/?",
    "https://dataerai.example.org/#top",
    "https://dataerai.example.org/dataerai",
    "https://dataerai.example.org/api/",
    "http://192.0.2.1",
    "http://dataerai.example.org",
    "http://localhost.example.org",
    "https://",
    "https://dataerai.example.org:99999",
    "https://data erai.example.org",
    "https://dataerai.example.org\n",
])
def test_a_dataerai_host_of_another_shape_is_refused(monkeypatch, host):
    """The token goes to this host: anything but a server, or clear text off this machine, is refused."""
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import HOST_ENV_VAR

    _dataerai_env(monkeypatch, NIMBUS_CATALOG_HOST=host)
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == HOST_ENV_VAR
    assert HOST_ENV_VAR in str(excinfo.value)


@pytest.mark.parametrize("host, hostname, port", [
    ("https://dataerai.example.org", "dataerai.example.org", 443),
    ("https://dataerai.example.org:8443/", "dataerai.example.org", 8443),
    ("http://localhost", "localhost", 80),
    ("https://[::1]", "::1", 443),
    ("http://[::1]", "::1", 80),
    ("https://[::1]:8443", "::1", 8443),
    ("https://[2001:db8::5]", "2001:db8::5", 443),
    ("https://[2001:db8::abcd]", "2001:db8::abcd", 443),
    # Written as the address 0:0:0:0:0:0:1:8443, and connected to as that,
    # on 443: never as ::1 port 8443, which is another machine.
    ("https://[::1:8443]", "::1:8443", 443),
])
def test_a_dataerai_host_connects_to_the_server_written_and_its_port_is_always_given(
        monkeypatch, host, hostname, port):
    """http.client given no port reads the last group of an IPv6 address as one."""
    from nimbus.catalog.config import dataerai_server

    monkeypatch.setenv(PAT_ENV_VAR, "a-token-of-some-length")
    server = dataerai_server(host)
    assert (server.hostname, server.port) == (hostname, port)


@pytest.mark.parametrize("host", [
    "https://[fe80::1%eth0]",
    "https://[fe80::1%25eth0]:8443",
    "https://[v1.dataerai.example.org]",
    "https://[::1",
    "https://[::1]]",
    "https://[[::1]]",
    "https://[::1]x:8443",
    "https://[127.0.0.1]",
    "https://[dataerai.example.org]",
])
def test_brackets_around_anything_but_an_ipv6_address_without_a_zone_are_refused(monkeypatch, host):
    """``urlsplit`` hands back what is between brackets as the server, IPvFuture and all."""
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import HOST_ENV_VAR

    _dataerai_env(monkeypatch, NIMBUS_CATALOG_HOST=host)
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == HOST_ENV_VAR


@pytest.mark.parametrize("host", [
    "https://me:s3cret-pw@dataerai.example.org",
    "ftp://me:s3cret-pw@dataerai.example.org",
    "me:s3cret-pw@dataerai.example.org",
    "https://me:s3cret-pw@dataerai.example.org:port",
    "https://me:s3cret-pw@dataerai.example.org ",
    "https://me:s3cret-pw@dataerai.example.org/path?q=1",
    "http://me:s3cret-pw@192.0.2.1",
    "https://dataerai.example.org/@s3cret-pw",
])
def test_a_password_in_the_host_is_not_repeated_in_the_refusal(monkeypatch, host):
    """Not with a second fault in the same value either: the refusal reaches run.json."""
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import HOST_ENV_VAR

    _dataerai_env(monkeypatch, NIMBUS_CATALOG_HOST=host)
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == HOST_ENV_VAR
    assert "s3cret-pw" not in str(excinfo.value)


@pytest.mark.parametrize("host", [
    "https://dataerai.example.org/s3cret-pw",
    "https://dataerai.example.org/?key=s3cret-pw",
    "https://dataerai.example.org/#s3cret-pw",
    "https://dataerai.example.org/s3cret-pw ",
])
def test_a_refused_host_is_not_repeated(monkeypatch, host):
    """AC-0001-80: no part of a refused host is quoted; a path or a server may hold a secret."""
    from nimbus.catalog import CatalogConfigError

    _dataerai_env(monkeypatch, NIMBUS_CATALOG_HOST=host)
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert "s3cret-pw" not in str(excinfo.value)
    assert "dataerai.example.org" not in str(excinfo.value)
    assert excinfo.value.variable == "NIMBUS_CATALOG_HOST"


@pytest.mark.parametrize("host", [
    "https://dataerai..example.org",
    "https://.dataerai.example.org",
    "https://" + "a" * 64 + ".example.org",
    "https://" + ".".join(["a" * 60] * 5),
    "https://h;x=1",
    "https://h%2eexample.org",
    "https://data​erai.example.org",
    "https://dаtaerai.example.org",  # a Cyrillic а
    "https://-dataerai.example.org",
    "https://dataerai-.example.org",
    "https://2130706433",
    "https://127.1",
    "https://0x7f.1",
])
def test_a_server_name_no_resolver_takes_as_written_is_refused(monkeypatch, host):
    """Refused naming the variable, not left for the IDNA codec to raise in the connection."""
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import HOST_ENV_VAR

    _dataerai_env(monkeypatch, NIMBUS_CATALOG_HOST=host)
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == HOST_ENV_VAR


@pytest.mark.parametrize("host", [
    "https://xn--dtaerai-2fg.example.org",
    "https://dataerai.example.org.",
    "https://data_erai.internal",
    "https://10.0.0.5:8443",
    "https://[2001:db8::1]",
    "https://dataerai",
])
def test_a_server_name_of_letters_digits_and_hyphens_or_an_address_is_accepted(monkeypatch, host):
    _dataerai_env(monkeypatch, NIMBUS_CATALOG_HOST=host)
    assert CatalogConfig.from_env().host == host


def test_a_token_pasted_into_another_variable_is_not_repeated(monkeypatch):
    """A refusal quotes the value it refuses, and must not carry the token with it."""
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import DATAERAI_PROJECT_ENV_VAR, PAT_ENV_VAR

    _dataerai_env(monkeypatch, **{PAT_ENV_VAR: "pasted-token-9f8e7d",
                                  DATAERAI_PROJECT_ENV_VAR: "pasted-token-9f8e7d"})
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == DATAERAI_PROJECT_ENV_VAR
    assert "pasted-token-9f8e7d" not in str(excinfo.value)


def test_printable_drops_lone_surrogates_which_no_stream_can_write():
    from nimbus.catalog.config import _printable as printable

    text = printable("Micro\ud800scopy TiO₂")
    assert text == "Microscopy TiO₂"
    text.encode("utf-8")


@pytest.mark.parametrize("value", ["1", "true", "yes"])
def test_dataerai_refuses_to_turn_tls_verification_off(monkeypatch, value):
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import CA_BUNDLE_ENV_VAR, INSECURE_ENV_VAR

    _dataerai_env(monkeypatch, NIMBUS_CATALOG_INSECURE=value)
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == INSECURE_ENV_VAR
    assert CA_BUNDLE_ENV_VAR in str(excinfo.value), "the refusal names the way that is allowed"


def test_dataerai_accepts_insecure_set_to_zero(monkeypatch):
    _dataerai_env(monkeypatch, NIMBUS_CATALOG_INSECURE="0")
    assert CatalogConfig.from_env().insecure is False


@pytest.mark.parametrize("variable", [
    "NIMBUS_CATALOG_DATAERAI_PROJECT", "NIMBUS_CATALOG_DATAERAI_COLLECTION"])
@pytest.mark.parametrize("value", [
    "Microscopy", "9b7e6d5c-4a3b", "{4d2a9c1e-0b3f-4e6a-8c7d-1e2f3a4b5c6d}",
    "4d2a9c1e0b3f4e6a8c7d1e2f3a4b5c6d", "urn:uuid:4d2a9c1e-0b3f-4e6a-8c7d-1e2f3a4b5c6d"])
def test_a_project_or_collection_that_is_not_a_uuid_is_refused(monkeypatch, variable, value):
    """Pasted text is used as it is or refused; a near-UUID is not repaired."""
    from nimbus.catalog import CatalogConfigError

    _dataerai_env(monkeypatch, **{variable: value})
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == variable


@pytest.mark.parametrize("variable", [
    "NIMBUS_CATALOG_DATAERAI_PROJECT", "NIMBUS_CATALOG_DATAERAI_COLLECTION"])
def test_an_unset_place_is_read_as_none_and_required_on_use(monkeypatch, variable):
    """``--places`` must work without them; anything that writes must not."""
    from nimbus.catalog import CatalogConfigError

    _dataerai_env(monkeypatch, **{variable: None})
    config = CatalogConfig.from_env()
    with pytest.raises(CatalogConfigError) as excinfo:
        config.require_dataerai_place()
    assert excinfo.value.variable == variable


@pytest.mark.parametrize("value", ["0", "-5", "1.5", "lots", "1e9", " 10", "²", "9" * 20,
                                   "9" * 4301])
def test_an_upload_threshold_that_is_not_a_whole_number_above_zero_is_refused(monkeypatch, value):
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import UPLOAD_MAX_BYTES_ENV_VAR

    _dataerai_env(monkeypatch, **{UPLOAD_MAX_BYTES_ENV_VAR: value})
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == UPLOAD_MAX_BYTES_ENV_VAR


def test_an_upload_threshold_is_read_for_kadi_only_when_set(monkeypatch):
    from nimbus.catalog.config import HOST_ENV_VAR, UPLOAD_MAX_BYTES_ENV_VAR

    monkeypatch.setenv(HOST_ENV_VAR, "https://kadi.invalid")
    monkeypatch.setenv(UPLOAD_MAX_BYTES_ENV_VAR, "1000")
    assert CatalogConfig.from_env().upload_max_bytes == 1000


def test_an_upload_threshold_past_int_s_digit_limit_is_a_config_error_for_kadi(monkeypatch):
    """Every caller of from_env catches CatalogConfigError; int()'s own ValueError none."""
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import HOST_ENV_VAR, UPLOAD_MAX_BYTES_ENV_VAR

    monkeypatch.setenv(HOST_ENV_VAR, "https://kadi.invalid")
    monkeypatch.setenv(UPLOAD_MAX_BYTES_ENV_VAR, "9" * 4301)
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == UPLOAD_MAX_BYTES_ENV_VAR


@pytest.mark.parametrize("value, expected", [("1", 1.0), ("300", 300.0), ("2.5", 2.5)])
def test_a_timeout_from_one_to_three_hundred_seconds_is_accepted(monkeypatch, value, expected):
    from nimbus.catalog.config import DATAERAI_TIMEOUT_ENV_VAR

    _dataerai_env(monkeypatch, **{DATAERAI_TIMEOUT_ENV_VAR: value})
    assert CatalogConfig.from_env().timeout_s == expected


@pytest.mark.parametrize("value", ["0", "0.99", "300.5", "nan", "inf", "soon"])
def test_a_timeout_outside_one_to_three_hundred_seconds_is_refused(monkeypatch, value):
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import DATAERAI_TIMEOUT_ENV_VAR

    _dataerai_env(monkeypatch, **{DATAERAI_TIMEOUT_ENV_VAR: value})
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == DATAERAI_TIMEOUT_ENV_VAR


def test_a_ca_bundle_that_is_not_a_file_is_refused_for_dataerai(monkeypatch, tmp_path):
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import CA_BUNDLE_ENV_VAR

    _dataerai_env(monkeypatch, **{CA_BUNDLE_ENV_VAR: str(tmp_path / "absent.pem")})
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.variable == CA_BUNDLE_ENV_VAR


def test_a_dataerai_config_carries_no_token(monkeypatch):
    _dataerai_env(monkeypatch)
    monkeypatch.setenv(PAT_ENV_VAR, "secret-value")
    assert "secret-value" not in repr(CatalogConfig.from_env())


def test_printable_drops_escape_sequences_controls_and_overrides():
    """What an instance names a project must not recolour or reorder a terminal."""
    from nimbus.catalog.config import _printable as printable

    # The ESC goes and what followed it stays, as text no terminal acts on:
    # a sequence dropped whole could take a character of a token with it.
    assert printable("Beamline \x1b[31mRed\x1b[0m") == "Beamline [31mRed[0m"
    assert printable("\x1bRed") == "Red"
    assert printable("a\x07b\x7fc\x9bd") == "abcd"
    assert printable("left‮right") == "leftright"
    assert printable("two\nlines") == "two lines"
    assert printable("x" * 400) == "x" * 299 + "…"


# --- config.shown: the one place what someone else wrote is shown through ----------------
#
# The fourth review of S-0001-1 (its F1, and the class it belongs to): the
# token is looked for before the text is changed in any way, and what is made
# printable is bounded by what is shown, not by the text.

_SECRET = "zq9-Secret\\ABC;77"


def _forms(token):
    """The token and what lowering, cutting at ';' and ``repr`` would make of it."""
    return [token, token.lower(), token.split(";")[0], repr(token)[1:-1]]


def _leaks(text):
    return [form for form in _forms(_SECRET) if form in text]


@pytest.fixture
def secret(monkeypatch):
    monkeypatch.setenv(PAT_ENV_VAR, _SECRET)
    return _SECRET


def test_shown_finds_a_token_split_by_an_invisible_character_where_the_cut_falls(secret):
    from nimbus.catalog.config import shown

    text = "x" * 295 + secret[:3] + "​" + secret[3:] + "y" * 50
    out = shown(text, 300)
    assert not _leaks(out) and secret[:3] not in out
    assert len(out) <= 300


def test_shown_shows_no_front_of_a_token_past_where_it_stopped_looking(secret):
    """Text of nothing but invisible characters is walked only so far; what it ends on is dropped."""
    from nimbus.catalog.config import _scanned, shown

    text = "​" * (_scanned(300 + len(secret)) - 5) + secret[:4] + "​" + secret[4:]
    out = shown(text, 300)
    assert secret[:4] not in out


def test_shown_costs_what_is_shown_and_not_the_length_of_the_text(secret, monkeypatch):
    """The fourth review's F2: a name was made printable whole before it was cut."""
    import unicodedata

    from nimbus.catalog import config
    from nimbus.catalog.config import _scanned, shown

    calls = []

    class Counting:
        @staticmethod
        def category(ch):
            calls.append(ch)
            return unicodedata.category(ch)

    monkeypatch.setattr(config, "unicodedata", Counting)
    shown("A" * 2_000_000, 120)
    shown("​" * 2_000_000, 120)
    assert len(calls) <= 2 * _scanned(120 + len(secret))


def test_shown_finds_a_token_that_str_of_an_exception_would_quote(secret):
    """``str`` of an exception of two arguments is their ``repr``, which doubles a backslash."""
    from nimbus.catalog.config import shown

    assert not _leaks(shown(ValueError("refused", secret)))
    assert not _leaks(shown(ValueError(f"refused {secret}")))
    assert not _leaks(shown(FileNotFoundError(2, "No such file", f"/ca/{secret}.pem")))
    assert not _leaks(shown(f"Bearer {secret}".encode()))


def test_shown_looks_before_it_lowers_cuts_or_makes_printable(secret):
    from nimbus.catalog.config import shown

    assert shown(f"text/{secret}; charset=utf-8", 80) == "text/<the token>; charset=utf-8"
    assert shown(f"\x1b[31m{secret}\x1b[0m", 300) == "[31m<the token>[0m"


# The F1 of the review 2026-12-08T1658: one ESC before a capital letter was
# dropped with the letter, and the token was printed but for that letter.
# The class: what nimbus does to the text to make it printable may take out
# no character a token holds, and no run of 12 of a token's characters is
# shown, whatever stands around it.

_REVIEW_TOKEN = "tok-REVIEW;4f6c1d2e9aQWERTYuiopASDFGHjkl"


def _runs_shown(token, text):
    """Every run of 12 of ``token``'s characters in ``text``, without regard to case."""
    low = text.lower()
    return [token[i:i + 12] for i in range(len(token) - 11) if token[i:i + 12].lower() in low]


@pytest.mark.parametrize("introducer", ["\x1b", "\x1b[", "\x1b]", "\x1b[3", "\x1b(", "\x9b",
                                        "\x1bP", "\x1b[?25"])
def test_shown_shows_no_run_of_a_token_an_escape_is_put_into(monkeypatch, introducer):
    from nimbus.catalog.config import shown

    monkeypatch.setenv(PAT_ENV_VAR, _REVIEW_TOKEN)
    t = _REVIEW_TOKEN
    for at in range(len(t) + 1):
        for text in (t[:at] + introducer + t[at:], f"It said: {t[:at]}{introducer}{t[at:]} ok"):
            out = shown(text, 300)
            assert not _runs_shown(t, out), (at, out)
            assert "<the token>" in out, (at, out)


def test_shown_shows_no_run_of_a_token_the_review_split():
    """The review's own reproduction, given the token as a request's and not the environment's."""
    from nimbus.catalog.config import shown

    t = _REVIEW_TOKEN
    for text in (t, t[:4] + "\x1b" + t[4:], t[:4] + "\x1b[" + t[4:], t[:11] + "\x1b[" + t[11:],
                 t[:4] + "\x1b[31m" + t[4:], t[:2] + "\x1b" + t[2:]):
        out = shown(text, 300, token=t)
        assert not _runs_shown(t, out), out


def test_printable_takes_out_no_character_that_can_be_printed():
    """What it returns is the text with control and format characters taken out, and no other."""
    from nimbus.catalog.config import _printable as printable

    text = "".join(chr(c) for c in range(0x20, 0x7f))
    for introducer in ("\x1b", "\x1b[", "\x9b", "​", "\x00"):
        for at in range(len(text)):
            assert printable(text[:at] + introducer + text[at:], 300) == (
                text[:at] + introducer.lstrip("\x1b\x9b​\x00") + text[at:])


@pytest.mark.parametrize("form", ["upper", "lower", "inserted", "dropped", "middle"])
def test_shown_hides_every_run_of_a_token_in_any_case(monkeypatch, form):
    from nimbus.catalog.config import shown

    t = _REVIEW_TOKEN
    monkeypatch.setenv(PAT_ENV_VAR, t)
    text = {"upper": t.upper(), "lower": t.lower(), "inserted": t[:20] + "*" + t[20:],
            "dropped": t[:20] + t[21:], "middle": t[5:30]}[form]
    out = shown(f"before {text} after", 300)
    assert not _runs_shown(t, out), out
    assert out.startswith("before <the token>") and out.endswith(" after")


def test_a_run_of_a_token_where_the_cut_falls_is_not_shown_in_part(monkeypatch):
    from nimbus.catalog.config import shown

    t = _REVIEW_TOKEN
    monkeypatch.setenv(PAT_ENV_VAR, t)
    for at in range(270, 300):
        out = shown("x" * at + t[3:].upper() + "y" * 50, 300)
        assert not _runs_shown(t, out) and len(out) <= 300, out
        assert out.startswith("x" * at) and "y" not in out, out


def test_hidden_names_runs_of_a_token_and_changes_nothing_else(monkeypatch):
    from nimbus.catalog.config import hidden

    t = _REVIEW_TOKEN
    monkeypatch.setenv(PAT_ENV_VAR, t)
    assert hidden(f"a {t[2:30].lower()} b") == "a <the token> b"
    assert hidden("a\x1b[31m b") == "a\x1b[31m b"


def test_a_port_holding_the_token_leaves_it_in_no_context(secret, monkeypatch):
    """The review 2026-12-08T1658's F4: ``from None`` hides a context, it does not drop it."""
    from nimbus.catalog import CatalogConfigError

    _dataerai_env(monkeypatch, NIMBUS_CATALOG_HOST=f"https://example.org:{secret}")
    with pytest.raises(CatalogConfigError) as excinfo:
        CatalogConfig.from_env()
    assert excinfo.value.__context__ is None and excinfo.value.__cause__ is None
    assert not _leaks(str(excinfo.value)), str(excinfo.value)


def test_the_repr_of_a_configuration_shows_no_token_in_a_field_that_is_not_text(monkeypatch):
    t = _REVIEW_TOKEN
    monkeypatch.setenv(PAT_ENV_VAR, t)
    config = CatalogConfig(host="https://example.org", ca_bundle=t.encode(),
                           external_base_uri=[t])
    assert not _runs_shown(t, repr(config)), repr(config)


@pytest.mark.parametrize("variable", [
    "NIMBUS_CATALOG_DATAERAI_TIMEOUT_S", "NIMBUS_CATALOG_UPLOAD_MAX_BYTES",
    "NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES", "NIMBUS_CATALOG_DATAERAI_PROJECT",
    "NIMBUS_CATALOG_DATAERAI_COLLECTION"])
def test_a_refused_value_is_not_repeated_whatever_the_token(secret, monkeypatch, variable):
    """AC-0001-80: the value is not quoted, so neither is a token pasted into it.

    Without ``NIMBUS_CATALOG_PAT`` set too: nimbus then knows no token to
    look for, and a refusal that quoted the value would show it.
    """
    from nimbus.catalog import CatalogConfigError

    _dataerai_env(monkeypatch, **{variable: secret})
    monkeypatch.delenv(PAT_ENV_VAR, raising=False)
    with pytest.raises(CatalogConfigError, match=variable) as excinfo:
        CatalogConfig.from_env()
    assert not _leaks(str(excinfo.value)), str(excinfo.value)


def test_the_repr_of_a_configuration_shows_no_token_pasted_into_it(secret):
    config = CatalogConfig(host=f"https://example.org/{secret}", external_base_uri=secret,
                           ca_bundle=secret)
    assert not _leaks(repr(config)), repr(config)
    assert repr(config).startswith("CatalogConfig(host='https://example.org/<the token>'")


@pytest.mark.parametrize("value", ["1_0", " 5 ", "1e2", "٣٠", "5.", "+5", "0x10"])
def test_a_timeout_is_ascii_digits_and_a_point_only(monkeypatch, value):
    """The first review's F11: ``float`` read each of these as a number."""
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import DATAERAI_TIMEOUT_ENV_VAR

    _dataerai_env(monkeypatch, **{DATAERAI_TIMEOUT_ENV_VAR: value})
    with pytest.raises(CatalogConfigError, match=DATAERAI_TIMEOUT_ENV_VAR):
        CatalogConfig.from_env()


@pytest.mark.parametrize("host, said", [
    ("https://example.org\\evil.org", "backslash"),
    ("https://example.org%00", "holds a %"),
    ("https://exa%6dple.org", "holds a %"),
])
def test_a_refused_host_is_told_what_is_wrong_with_it(monkeypatch, host, said):
    """The third review's F8: each was refused for what the quoted part did not show."""
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import HOST_ENV_VAR

    _dataerai_env(monkeypatch, **{HOST_ENV_VAR: host})
    with pytest.raises(CatalogConfigError, match=said):
        CatalogConfig.from_env()


# --- S-0001-11: the daemon's threshold, and what plain HTTP may reach ----------------------


def test_the_daemon_threshold_defaults_to_a_gibibyte(monkeypatch):
    from nimbus.catalog.config import DATAERAI_DAEMON_MIN_BYTES_ENV_VAR

    _dataerai_env(monkeypatch, **{DATAERAI_DAEMON_MIN_BYTES_ENV_VAR: None})
    assert CatalogConfig.from_env().daemon_min_bytes == 1073741824


@pytest.mark.parametrize("value, read", [("0", 0), ("1099511627776", 1099511627776),
                                         ("1048576", 1048576)])
def test_the_daemon_threshold_is_read_across_its_range(monkeypatch, value, read):
    from nimbus.catalog.config import DATAERAI_DAEMON_MIN_BYTES_ENV_VAR

    _dataerai_env(monkeypatch, **{DATAERAI_DAEMON_MIN_BYTES_ENV_VAR: value})
    assert CatalogConfig.from_env().daemon_min_bytes == read


@pytest.mark.parametrize("value", ["1099511627777", "9" * 5000, "-1", "1e9", "1_0", "١٠",
                                   " 10", "0x10"])
def test_a_daemon_threshold_outside_its_range_or_form_is_refused_by_name(monkeypatch, value):
    """AC-0001-80 (d): a number of 5000 digits among them, refused before ``int`` is asked."""
    from nimbus.catalog import CatalogConfigError
    from nimbus.catalog.config import DATAERAI_DAEMON_MIN_BYTES_ENV_VAR

    _dataerai_env(monkeypatch, **{DATAERAI_DAEMON_MIN_BYTES_ENV_VAR: value})
    with pytest.raises(CatalogConfigError, match=DATAERAI_DAEMON_MIN_BYTES_ENV_VAR):
        CatalogConfig.from_env()


def test_a_kadi_deployment_does_not_read_the_daemon_threshold(monkeypatch):
    """A Kadi deployment that sets nothing new behaves exactly as today, and this is new."""
    monkeypatch.setenv("NIMBUS_CATALOG_HOST", "https://kadi.example.org")
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES", "not a number")
    assert CatalogConfig.from_env().backend == "kadi"


@pytest.mark.parametrize("host", ["http://[::ffff:127.0.0.1]", "http://0x7f000001",
                                  "http://0177.0.0.1", "https://0x7f000001"])
def test_plain_http_reaches_only_this_machine_written_plainly(monkeypatch, host):
    """An address in a form nobody writes on purpose, or mapped into IPv6, is not the loopback."""
    from nimbus.catalog import CatalogConfigError

    _dataerai_env(monkeypatch, NIMBUS_CATALOG_HOST=host)
    with pytest.raises(CatalogConfigError, match="NIMBUS_CATALOG_HOST"):
        CatalogConfig.from_env()


@pytest.mark.parametrize("host", ["http://localhost:8000", "http://127.0.0.2:8000",
                                  "http://[::1]:8000", "https://[::ffff:192.0.2.1]"])
def test_the_loopback_and_an_address_over_tls_are_accepted(monkeypatch, host):
    _dataerai_env(monkeypatch, NIMBUS_CATALOG_HOST=host)
    assert CatalogConfig.from_env().host == host
