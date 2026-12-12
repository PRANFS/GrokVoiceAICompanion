"""Tests for app/character_store.py (Path B, B1). No network."""

from __future__ import annotations

import asyncio
import json
import os
import time

import pytest

from app import character_store as store

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32
PSD = b"8BPS\x00\x01" + b"\x00" * 64

BAD_IDS = [
    "../x",
    "..\\x",
    "../../etc/passwd",
    "",
    "_candidates",
    "A" * 32,  # upper case
    "g" * 32,  # not hex
    "a" * 31,
    "a" * 33,
    "a" * 31 + "/",
    "a" * 30 + "/.",
    " " + "a" * 31,
    "a" * 32 + "\n",
    None,
    123,
]


class FakeClock:
    def __init__(self, start: float = 1_765_000_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch, tmp_path):
    fake = FakeClock()
    monkeypatch.setattr(store, "CHARACTERS_DIR", tmp_path / "characters")
    monkeypatch.setattr(store, "clock", fake)
    store.ensure_dirs()
    return fake


def meta(**overrides):
    base = {
        "name": "Mira",
        "description": "a shy librarian with silver twin-tails and round glasses",
        "image_prompt": "Anime-style character illustration of ...",
        "image_model": "grok-imagine-image-2.0",
        "checks": {"single_character": True, "note": ""},
        "decomposer": {"provider": "hf_space", "resolution": 768},
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------- IDs


def test_new_id_is_valid_and_unique():
    ids = {store.new_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(store.valid_id(i) for i in ids)


@pytest.mark.parametrize("bad", BAD_IDS)
def test_valid_id_rejects(bad):
    assert store.valid_id(bad) is False


@pytest.mark.parametrize("bad", BAD_IDS)
def test_sync_helpers_reject_bad_ids(clock, bad):
    with pytest.raises(store.InvalidIdError):
        store.character_dir(bad)
    with pytest.raises(store.InvalidIdError):
        store.candidate_dir(bad)
    with pytest.raises(store.InvalidIdError):
        store.candidate_path(bad, 0)
    with pytest.raises(store.InvalidIdError):
        store.read(bad)
    with pytest.raises(store.InvalidIdError):
        store.psd_path(bad)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["../x", "..\\x", "_candidates", "A" * 32])
async def test_async_functions_reject_bad_ids_before_disk(clock, bad, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("disk touched")

    monkeypatch.setattr(store, "_atomic_write", boom)
    monkeypatch.setattr(store, "_rmtree", boom)
    for call in (
        store.update(bad, name="X"),
        store.delete(bad),
        store.write_psd(bad, PSD),
        store.write_rig_settings(bad, {}),
        store.delete_rig_settings(bad),
        store.save_candidates(bad, [PNG]),
    ):
        with pytest.raises(store.InvalidIdError):
            await call


def test_containment_check(clock, tmp_path):
    with pytest.raises(store.InvalidIdError):
        store._contained(tmp_path / "elsewhere")
    with pytest.raises(store.InvalidIdError):
        store._contained(store.CHARACTERS_DIR)  # the root itself is not a valid target
    with pytest.raises(store.InvalidIdError):
        store._contained(store.CHARACTERS_DIR / ".." / "x")
    inside = store._contained(store.CHARACTERS_DIR / ("a" * 32))
    assert inside.parent == store.CHARACTERS_DIR.resolve()


def test_containment_check_rejects_symlink_escape(clock, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    link = store.CHARACTERS_DIR / ("b" * 32)
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available to this user")
    with pytest.raises(store.InvalidIdError):
        store.character_dir("b" * 32)


# ------------------------------------------------------------------ create


@pytest.mark.asyncio
async def test_create_and_read(clock):
    record = await store.create(meta(), JPG, "jpeg")
    char_id = record["id"]
    assert store.valid_id(char_id)
    assert record["status"] == "queued"
    assert record["schema"] == 1
    assert record["created_at"] == "2025-12-06T05:46:40Z"
    assert record["files"] == {"source": "source.jpg", "psd": None, "rig_settings": None}
    assert record["error"] is None and record["error_kind"] is None
    assert record["rig"] == {"merge_neck": False}
    assert record["checks"] == {"single_character": True, "note": ""}

    folder = store.CHARACTERS_DIR / char_id
    assert (folder / "source.jpg").read_bytes() == JPG
    on_disk = json.loads((folder / "character.json").read_text(encoding="utf-8"))
    assert on_disk == record
    assert store.read(char_id) == record
    assert store.source_path(char_id) == (folder / "source.jpg").resolve()
    assert not [p for p in folder.iterdir() if p.name.startswith(".tmp-")]


@pytest.mark.asyncio
async def test_create_cleans_name_and_description(clock):
    record = await store.create(
        meta(name="  Mi\x00ra" + chr(0x202E) + "\n ", description="  two\n\tlines   here "), PNG, "png"
    )
    assert record["name"] == "Mira"
    assert record["description"] == "two lines here"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "data", "ext"),
    [
        ({"name": ""}, PNG, "png"),
        ({"name": "   \n"}, PNG, "png"),
        ({"name": "x" * 41}, PNG, "png"),
        ({"name": 5}, PNG, "png"),
        ({"description": ""}, PNG, "png"),
        ({"description": "d" * 501}, PNG, "png"),
        ({"unexpected": 1}, PNG, "png"),
        ({"rig": {"merge_neck": "yes"}}, PNG, "png"),
        ({"checks": ["not", "a", "dict"]}, PNG, "png"),
        ({}, PNG, "jpg"),  # extension does not match the bytes
        ({}, b"GIF89a" + b"\x00" * 20, "png"),
        ({}, PNG, "gif"),
    ],
)
async def test_create_rejects_bad_input(clock, overrides, data, ext):
    with pytest.raises(store.ValidationError):
        await store.create(meta(**overrides), data, ext)
    assert store.list_summaries() == []


@pytest.mark.asyncio
async def test_name_limits(clock):
    assert (await store.create(meta(name="x" * 40), PNG, "png"))["name"] == "x" * 40
    assert (await store.create(meta(description="d" * 500), PNG, "png"))["description"] == "d" * 500


# -------------------------------------------------------------------- list


@pytest.mark.asyncio
async def test_list_summaries_newest_first(clock):
    first = await store.create(meta(name="First"), PNG, "png")
    clock.advance(60)
    second = await store.create(meta(name="Second"), WEBP, "webp")
    clock.advance(60)
    third = await store.create(meta(name="Third"), JPG, "jpg")

    rows = store.list_summaries()
    assert [r["name"] for r in rows] == ["Third", "Second", "First"]
    assert rows[0] == {
        "id": third["id"],
        "name": "Third",
        "status": "queued",
        "created_at": third["created_at"],
        "thumbnail_url": f"/character-files/{third['id']}/source.jpg",
    }
    assert rows[1]["thumbnail_url"] == f"/character-files/{second['id']}/source.webp"
    assert rows[2]["id"] == first["id"]


@pytest.mark.asyncio
async def test_list_skips_junk(clock):
    await store.create(meta(), PNG, "png")
    (store.CHARACTERS_DIR / "not-an-id").mkdir()
    broken = store.CHARACTERS_DIR / ("c" * 32)
    broken.mkdir()
    (broken / "character.json").write_text("{not json", encoding="utf-8")
    (store.CHARACTERS_DIR / ("d" * 32)).mkdir()  # no metadata at all
    rows = store.list_summaries()
    assert len(rows) == 1 and rows[0]["name"] == "Mira"


def test_list_with_missing_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "CHARACTERS_DIR", tmp_path / "nothing-here")
    assert store.list_summaries() == []


# ------------------------------------------------------------------ update


@pytest.mark.asyncio
async def test_update_fields(clock):
    char_id = (await store.create(meta(), PNG, "png"))["id"]

    rec = await store.update(char_id, status="decomposing", status_detail="Waiting in the queue")
    assert rec["status"] == "decomposing" and rec["status_detail"] == "Waiting in the queue"

    rec = await store.update(char_id, status="failed", error="Boom", error_kind="quota")
    assert (rec["status"], rec["error"], rec["error_kind"]) == ("failed", "Boom", "quota")

    # Retry: going back to queued clears the error.
    rec = await store.update(char_id, status="queued")
    assert rec["error"] is None and rec["error_kind"] is None

    rec = await store.update(char_id, decomposer={"duration_s": 96.4})
    assert rec["decomposer"] == {"provider": "hf_space", "resolution": 768, "duration_s": 96.4}

    rec = await store.update(char_id, rig={"merge_neck": True}, name="  Nova ")
    assert rec["rig"] == {"merge_neck": True} and rec["name"] == "Nova"

    assert store.read(char_id) == rec
    assert store.list_summaries()[0]["name"] == "Nova"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"status": "done"},
        {"error_kind": "weird"},
        {"name": ""},
        {"rig": {"merge_neck": 1}},
        {"rig": {"other": True}},
        {"decomposer": "x"},
        {"files": {}},
        {"id": "f" * 32},
        {"created_at": "now"},
    ],
)
async def test_update_rejects(clock, fields):
    char_id = (await store.create(meta(), PNG, "png"))["id"]
    before = store.read(char_id)
    with pytest.raises(store.ValidationError):
        await store.update(char_id, **fields)
    assert store.read(char_id) == before


@pytest.mark.asyncio
async def test_update_missing_character(clock):
    with pytest.raises(store.CharacterNotFoundError):
        await store.update("e" * 32, name="X")
    with pytest.raises(store.CharacterNotFoundError):
        store.read("e" * 32)


@pytest.mark.asyncio
async def test_ready_requires_psd(clock):
    char_id = (await store.create(meta(), PNG, "png"))["id"]
    with pytest.raises(store.ValidationError):
        await store.update(char_id, status="ready")
    rec = await store.write_psd(char_id, PSD)
    assert rec["files"]["psd"] == "layers.psd"
    assert rec["status"] == "queued"  # write_psd does not change the status
    rec = await store.update(char_id, status="ready", decomposer={"duration_s": 1.0})
    assert rec["status"] == "ready"
    assert (store.CHARACTERS_DIR / char_id / "layers.psd").read_bytes() == PSD


@pytest.mark.asyncio
async def test_concurrent_updates_are_serialized(clock):
    char_id = (await store.create(meta(decomposer={}), PNG, "png"))["id"]
    await asyncio.gather(*(store.update(char_id, decomposer={f"k{i}": i}) for i in range(25)))
    assert store.read(char_id)["decomposer"] == {f"k{i}": i for i in range(25)}


@pytest.mark.asyncio
async def test_cancelled_write_keeps_the_lock_until_its_disk_work_ends(clock, monkeypatch):
    """Cancelling a write (DELETE cancels a running job mid-update) must not let
    the next writer run while the cancelled write's thread is still on disk."""
    char_id = (await store.create(meta(), PNG, "png"))["id"]
    events: list[str] = []
    real_update, real_delete = store._update_sync, store._delete_sync

    def slow_update(cid, fields):
        events.append("update start")
        time.sleep(0.3)
        out = real_update(cid, fields)
        events.append("update end")
        return out

    def spy_delete(cid):
        events.append("delete")
        return real_delete(cid)

    monkeypatch.setattr(store, "_update_sync", slow_update)
    monkeypatch.setattr(store, "_delete_sync", spy_delete)
    task = asyncio.create_task(store.update(char_id, name="Other"))
    while not events:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await store.delete(char_id) is True
    assert events == ["update start", "update end", "delete"]
    assert not (store.CHARACTERS_DIR / char_id).exists()


@pytest.mark.asyncio
async def test_atomic_replace_retries_permission_error(clock, monkeypatch):
    char_id = (await store.create(meta(), PNG, "png"))["id"]
    real_replace = os.replace
    failures = {"left": 3}

    def flaky_replace(src, dst):
        if failures["left"]:
            failures["left"] -= 1
            raise PermissionError(13, "file in use")
        return real_replace(src, dst)

    monkeypatch.setattr(store.os, "replace", flaky_replace)
    monkeypatch.setattr(store, "_IO_RETRY_STEP_S", 0.001)
    rec = await store.update(char_id, name="Retried")
    assert rec["name"] == "Retried" and store.read(char_id)["name"] == "Retried"
    assert failures["left"] == 0


@pytest.mark.asyncio
async def test_atomic_write_failure_leaves_old_file_and_no_temp(clock, monkeypatch):
    char_id = (await store.create(meta(), PNG, "png"))["id"]

    def always_locked(src, dst):
        raise PermissionError(13, "file in use")

    with monkeypatch.context() as patch:
        patch.setattr(store.os, "replace", always_locked)
        patch.setattr(store, "_IO_RETRY_STEP_S", 0.0)
        with pytest.raises(PermissionError):
            await store.update(char_id, name="Never")
    folder = store.CHARACTERS_DIR / char_id
    assert json.loads((folder / "character.json").read_text(encoding="utf-8"))["name"] == "Mira"
    assert not [p for p in folder.iterdir() if p.name.startswith(".tmp-")]


# --------------------------------------------------------------- PSD / rig


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        b"8BPS\x00\x02" + b"\x00" * 64,  # PSB (version 2)
        b"8BPS\x00\x01",  # shorter than the PSD header
        b"<html>not a psd</html>" + b"\x00" * 32,
        PNG,
    ],
)
async def test_write_psd_rejects_non_psd(clock, data):
    char_id = (await store.create(meta(), PNG, "png"))["id"]
    with pytest.raises(store.ValidationError):
        await store.write_psd(char_id, data)
    assert not (store.CHARACTERS_DIR / char_id / "layers.psd").exists()


@pytest.mark.asyncio
async def test_write_psd_size_limit(clock, monkeypatch):
    char_id = (await store.create(meta(), PNG, "png"))["id"]
    assert store.MAX_PSD_BYTES == 128 * 1024 * 1024
    monkeypatch.setattr(store, "MAX_PSD_BYTES", len(PSD) - 1)
    with pytest.raises(store.PayloadTooLargeError):
        await store.write_psd(char_id, PSD)


@pytest.mark.asyncio
async def test_write_psd_missing_character(clock):
    with pytest.raises(store.CharacterNotFoundError):
        await store.write_psd("e" * 32, PSD)


@pytest.mark.asyncio
async def test_rig_settings(clock):
    char_id = (await store.create(meta(), PNG, "png"))["id"]
    rec = await store.write_rig_settings(char_id, {"springs": {"hair": 0.4}, "名前": "ミラ"})
    assert rec["files"]["rig_settings"] == "rig-settings.json"
    saved = json.loads((store.CHARACTERS_DIR / char_id / "rig-settings.json").read_text("utf-8"))
    assert saved == {"springs": {"hair": 0.4}, "名前": "ミラ"}

    for bad in ([1, 2], "text", None, {"x": float("nan")}, {"x": object()}):
        with pytest.raises(store.ValidationError):
            await store.write_rig_settings(char_id, bad)
    with pytest.raises(store.PayloadTooLargeError):
        await store.write_rig_settings(char_id, {"blob": "x" * (256 * 1024)})
    # Exactly at the limit is accepted.
    filler = 256 * 1024 - len(json.dumps({"blob": ""}).encode())
    await store.write_rig_settings(char_id, {"blob": "x" * filler})


@pytest.mark.asyncio
async def test_delete_rig_settings(clock):
    char_id = (await store.create(meta(), PNG, "png"))["id"]
    path = store.CHARACTERS_DIR / char_id / "rig-settings.json"
    await store.write_rig_settings(char_id, {"a": 1})
    assert path.exists()

    rec = await store.delete_rig_settings(char_id)
    assert rec["files"]["rig_settings"] is None
    assert store.read(char_id)["files"] == {
        "source": "source.png", "psd": None, "rig_settings": None,
    }
    assert not path.exists()
    # Idempotent: nothing to remove is not an error, and nothing else changes.
    assert await store.delete_rig_settings(char_id) == store.read(char_id)
    assert store.read(char_id)["name"] == "Mira"


@pytest.mark.asyncio
async def test_delete_rig_settings_removes_a_file_the_record_does_not_name(clock):
    """A file left behind (for example by an earlier failed unlink) is removed."""
    char_id = (await store.create(meta(), PNG, "png"))["id"]
    path = store.CHARACTERS_DIR / char_id / "rig-settings.json"
    path.write_text("{}", encoding="utf-8")
    rec = await store.delete_rig_settings(char_id)
    assert rec["files"]["rig_settings"] is None
    assert not path.exists()


@pytest.mark.asyncio
async def test_delete_rig_settings_clears_the_record_before_the_file(clock, monkeypatch):
    """A file Windows keeps locked: an error, but the record already says
    null, so the browser no longer applies the file."""
    char_id = (await store.create(meta(), PNG, "png"))["id"]
    await store.write_rig_settings(char_id, {"a": 1})

    def locked(self, *args, **kwargs):
        raise PermissionError(13, "file in use")

    monkeypatch.setattr(store, "_IO_RETRY_STEP_S", 0.0)
    monkeypatch.setattr(store.Path, "unlink", locked)
    with pytest.raises(store.CharacterStoreError):
        await store.delete_rig_settings(char_id)
    assert store.read(char_id)["files"]["rig_settings"] is None


@pytest.mark.asyncio
async def test_delete_rig_settings_missing_character(clock):
    with pytest.raises(store.CharacterNotFoundError):
        await store.delete_rig_settings("e" * 32)


# ------------------------------------------------------------------ delete


@pytest.mark.asyncio
async def test_delete_removes_directory(clock):
    keep = (await store.create(meta(name="Keep"), PNG, "png"))["id"]
    gone = (await store.create(meta(name="Gone"), PNG, "png"))["id"]
    await store.write_psd(gone, PSD)
    await store.write_rig_settings(gone, {"a": 1})
    assert await store.delete(gone) is True
    assert not (store.CHARACTERS_DIR / gone).exists()
    assert [r["id"] for r in store.list_summaries()] == [keep]
    assert await store.delete(gone) is False
    with pytest.raises(store.CharacterNotFoundError):
        store.read(gone)


# -------------------------------------------------------------- candidates


@pytest.mark.asyncio
async def test_save_candidates_and_lookup(clock):
    job = store.new_id()
    urls = await store.save_candidates(job, [PNG, JPG, WEBP])
    assert urls == [
        f"/character-files/_candidates/{job}/0.png",
        f"/character-files/_candidates/{job}/1.jpg",
        f"/character-files/_candidates/{job}/2.webp",
    ]
    assert store.candidate_path(job, 0).name == "0.png"
    assert store.candidate_path(job, 1).name == "1.jpg"
    assert store.candidate_path(job, 2).name == "2.webp"
    assert store.candidate_path(job, 3) is None
    assert store.candidate_path(store.new_id(), 0) is None
    assert store.read_candidate(job, 2) == (WEBP, "webp")
    assert store.read_candidate(job, 5) is None
    for bad_index in (-1, 10, True, "0", 1.0):
        with pytest.raises(store.ValidationError):
            store.candidate_path(job, bad_index)

    # The same job cannot be written twice.
    with pytest.raises(store.ValidationError):
        await store.save_candidates(job, [PNG])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "images",
    [
        [PNG, b"GIF89a" + b"\x00" * 20],
        [b""],
        [b"RIFF\x00\x00\x00\x00AVI " + b"\x00" * 10],
        [],
        [PNG] * 11,
    ],
)
async def test_save_candidates_refuses_unknown_formats(clock, images):
    job = store.new_id()
    with pytest.raises(store.ValidationError):
        await store.save_candidates(job, images)
    assert not (store.CHARACTERS_DIR / "_candidates" / job).exists()


@pytest.mark.asyncio
async def test_candidate_round_trip_into_character(clock):
    job = store.new_id()
    await store.save_candidates(job, [JPG])
    data, ext = store.read_candidate(job, 0)
    record = await store.create(meta(), data, ext)
    assert record["files"]["source"] == "source.jpg"


@pytest.mark.asyncio
async def test_prune_candidates_by_age(clock):
    old_job, new_job = store.new_id(), store.new_id()
    await store.save_candidates(old_job, [PNG])
    await store.save_candidates(new_job, [PNG])
    base = store.CHARACTERS_DIR / "_candidates"
    # Folder ages relative to the fake clock: 25 h and 23 h.
    os.utime(base / old_job, (clock.now - 25 * 3600, clock.now - 25 * 3600))
    os.utime(base / new_job, (clock.now - 23 * 3600, clock.now - 23 * 3600))
    (base / "not-a-job").mkdir()

    assert await store.prune_candidates() == 1
    assert not (base / old_job).exists()
    assert (base / new_job).exists()
    assert (base / "not-a-job").exists()

    clock.advance(2 * 3600)  # now the second one is 25 h old
    assert await store.prune_candidates(max_age_hours=24) == 1
    assert not (base / new_job).exists()

    # An explicit `now` overrides the clock.
    job = store.new_id()
    await store.save_candidates(job, [PNG])
    assert await store.prune_candidates(max_age_hours=1, now=clock.now - 10**9) == 0
    assert (base / job).exists()


@pytest.mark.asyncio
async def test_prune_with_missing_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "CHARACTERS_DIR", tmp_path / "nothing-here")
    assert await store.prune_candidates() == 0


# ---------------------------------------------------------------- recovery


@pytest.mark.asyncio
async def test_recover_interrupted(clock):
    queued = (await store.create(meta(name="Q"), PNG, "png"))["id"]
    running = (await store.create(meta(name="R"), PNG, "png"))["id"]
    ready = (await store.create(meta(name="Done"), PNG, "png"))["id"]
    failed = (await store.create(meta(name="F"), PNG, "png"))["id"]
    await store.update(running, status="decomposing", status_detail="Separating layers")
    await store.write_psd(ready, PSD)
    await store.update(ready, status="ready")
    await store.update(failed, status="failed", error="quota gone", error_kind="quota")
    leftover = store.CHARACTERS_DIR / running / ".tmp-abc.tmp"
    leftover.write_bytes(b"half written")

    changed = await store.recover_interrupted()
    assert sorted(changed) == sorted([queued, running])
    for char_id in (queued, running):
        rec = store.read(char_id)
        assert rec["status"] == "failed"
        assert rec["error_kind"] == "interrupted"
        assert rec["error"] == "The server restarted while this character was being made."
        assert rec["status_detail"] == "The server restarted while this character was being made."
    assert store.read(ready)["status"] == "ready"
    assert store.read(failed)["error_kind"] == "quota"
    assert not leftover.exists()
    assert await store.recover_interrupted() == []


def test_psd_header_and_image_detection():
    assert store.psd_header_ok(PSD)
    assert not store.psd_header_ok(b"8BPS\x00\x02" + b"\x00" * 30)
    assert not store.psd_header_ok("8BPS")
    assert store.detect_image_ext(PNG) == "png"
    assert store.detect_image_ext(JPG) == "jpg"
    assert store.detect_image_ext(WEBP) == "webp"
    assert store.detect_image_ext(b"BM" + b"\x00" * 20) is None
    assert store.detect_image_ext("not bytes") is None
