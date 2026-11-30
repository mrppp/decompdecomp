"""Tests for the read-only MC1 triage queues and explicit console override."""
import inspect
import json
import sqlite3

import pytest

from decompnet import consoles
from decompnet.app import mc1_triage
from decompnet.app.engine.importing import ImportMixin


class Store:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE functions(
              id INTEGER PRIMARY KEY, name TEXT, status TEXT, best_score INTEGER,
              n_insns INTEGER, size INTEGER, attempts INTEGER, meta TEXT,
              best_source TEXT, unit TEXT, vram INTEGER, gone_mark TEXT
            );
            CREATE TABLE attempts(
              id INTEGER PRIMARY KEY, function_id INTEGER, agent_id INTEGER,
              score INTEGER, compiled INTEGER, via TEXT, created_at REAL,
              score_improved INTEGER
            );
            """
        )

    def all(self, query, *args):
        return self.db.execute(query, args).fetchall()

    def add(self, name, status="open", score=None, n_insns=None, size=None, meta=None, best_source=None):
        cur = self.db.execute(
            "INSERT INTO functions(name,status,best_score,n_insns,size,attempts,meta,best_source,unit,vram) "
            "VALUES(?,?,?,?,?,0,?,?,?,?)",
            (name, status, score, n_insns, size, json.dumps(meta or {}), best_source, "", 0),
        )
        return cur.lastrowid

    def dump(self):
        return (
            self.db.execute("SELECT * FROM functions ORDER BY id").fetchall(),
            self.db.execute("SELECT * FROM attempts ORDER BY id").fetchall(),
        )


@pytest.fixture
def store():
    return Store()


def test_classification_uses_evidence_not_score(store):
    asm = store.add("func_00010000", status="asm", score=0)
    meta_asm = store.add("func_00010001", meta={"asm_code": "pragma aux"})
    runtime = store.add("func_00010002", meta={"symbol": "memset"})
    glue = store.add("func_00010003", n_insns=3, size=12)
    game = store.add("SetAnimationPosition", meta={"symbol": "SetAnimationPosition"})
    unknown = store.add("func_00010005", n_insns=200, size=800)

    rows = {r["id"]: r for r in store.all("SELECT * FROM functions")}
    assert mc1_triage.classify(rows[asm])[0] == "intentional_asm"
    assert mc1_triage.classify(rows[meta_asm])[0] == "intentional_asm"
    assert mc1_triage.classify(rows[runtime])[0] == "watcom_runtime"
    assert mc1_triage.classify(rows[glue])[0] == "compiler_glue"
    assert mc1_triage.classify(rows[game])[0] == "game_logic"
    assert mc1_triage.classify(rows[unknown])[0] == "unknown"


def test_bucket_boundaries_and_queue_fields(store):
    store.add("func_00000020", score=20)
    store.add("func_00000021", score=21)
    store.add("func_00000064", score=100)
    store.add("func_00000065", score=101)
    fid = store.add("func_000000FF")
    store.db.execute(
        "INSERT INTO attempts(function_id,agent_id,score,compiled,via,created_at,score_improved) "
        "VALUES(?,?,?,?,?,?,?)",
        (fid, 1, 17, 1, "test", 1.0, 0),
    )

    counts = mc1_triage.buckets(store)
    assert counts == {"<=20": 1, "21-100": 2, ">100": 1, "unbucketed": 1}
    assert [r["name"] for r in mc1_triage.queue(store, "<=20")] == ["func_00000020"]
    assert [r["name"] for r in mc1_triage.queue(store, "21-100")] == ["func_00000021", "func_00000064"]
    assert [r["name"] for r in mc1_triage.queue(store, ">100")] == ["func_00000065"]
    unbucketed = mc1_triage.queue(store, "unbucketed")
    assert len(unbucketed) == 1
    assert unbucketed[0]["last_attempt"]["via"] == "test"


def test_retry_state_uses_only_recent_attempts(store):
    fid = store.add("func_00000010", score=10)
    for n in range(3):
        store.db.execute(
            "INSERT INTO attempts(function_id,agent_id,score,compiled,via,created_at,score_improved) "
            "VALUES(?,?,?,?,?,?,?)",
            (fid, 1, 10, 1, "test", float(n), 0),
        )
    item = mc1_triage.queue(store, "<=20")[0]
    assert item["retry_state"] == "stop"
    assert item["non_improving_streak"] == 3

    store.db.execute(
        "INSERT INTO attempts(function_id,agent_id,score,compiled,via,created_at,score_improved) "
        "VALUES(?,?,?,?,?,?,?)",
        (fid, 1, 4, 1, "test", 4.0, 1),
    )
    item = mc1_triage.queue(store, "<=20")[0]
    assert item["retry_state"] == "continue"
    assert item["non_improving_streak"] == 0


def test_summary_and_queue_do_not_mutate(store):
    store.add("func_00000001", score=1, meta={"source": "src/auto/a.c"})
    before = store.dump()
    mc1_triage.summary(store)
    mc1_triage.queue(store, "<=20")
    assert store.dump() == before


def test_console_by_id_is_strict():
    assert consoles.by_id("n64").id == "n64"
    with pytest.raises(Exception):
        consoles.by_id("definitely-not-a-console")


def test_import_rom_accepts_console_override():
    params = inspect.signature(ImportMixin.import_rom).parameters
    assert "console" in params
    assert params["console"].default is None
