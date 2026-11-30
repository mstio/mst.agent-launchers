"""Tests fuer "Letzte Sitzungen wiederherstellen" in bin/agent-launcher-status
(erfundene Sitzungen in einem Temp-Home, ohne Journal, ohne laufende Agenten).

Aufruf: python3 -m unittest discover -s tests
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "agent-launcher-status"
ID_A = "11111111-1111-4111-8111-111111111111"
ID_B = "22222222-2222-4222-8222-222222222222"
ID_X = "01a1aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"
T_SHUTDOWN = 1_800_000_000.0
T_BOOT = T_SHUTDOWN + 3600


def temp_home():
    # Nicht unter /tmp: Dort liegende Sitzungsordner werden bewusst ausgelassen.
    basis = os.environ.get("XDG_RUNTIME_DIR")
    return tempfile.mkdtemp(dir=basis if basis and os.path.isdir(basis) else Path(__file__).resolve().parent)


def lade(home):
    env = {"HOME": home, "CLAUDE_CONFIG_DIR": os.path.join(home, ".claude"),
           "XDG_STATE_HOME": os.path.join(home, ".local/state"), "CODEX_HOME": ""}
    sys.dont_write_bytecode = True
    with mock.patch.dict(os.environ, env):
        loader = importlib.machinery.SourceFileLoader("agent_launcher_status", str(SCRIPT))
        spec = importlib.util.spec_from_loader("agent_launcher_status", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
    mod.HOME = Path(home)
    return mod


class WiederherstellenTest(unittest.TestCase):
    def setUp(self):
        self.home = temp_home()
        self.env = mock.patch.dict(os.environ, {"HOME": self.home, "CLAUDE_CONFIG_DIR": os.path.join(self.home, ".claude")})
        self.env.start()
        self.m = lade(self.home)
        self.work = os.path.join(self.home, "Work")
        os.makedirs(self.work)
        self.boot = "alt"
        self.m.boot_id = lambda: self.boot
        self.m.boot_time = lambda: T_BOOT
        self.m.boot_end = lambda boot: T_SHUTDOWN if boot == "alt" else None
        self.open = []
        self.m.open_sessions = lambda: list(self.open)
        for sid in (ID_A, ID_B):
            self.transkript(sid, T_SHUTDOWN - 5)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    def transkript(self, sid, mtime):
        folder = Path(self.home, ".claude/projects", self.work.replace("/", "-"))
        folder.mkdir(parents=True, exist_ok=True)
        f = folder / f"{sid}.jsonl"
        f.write_text("{}\n")
        os.utime(f, (mtime, mtime))
        return f

    def claude(self, sid, cwd=None):
        return {"agent": "claude", "account": "", "id": sid, "cwd": cwd or self.work}

    def neustart(self):
        self.boot = "neu"
        self.m.record_open_sessions(now=T_BOOT + 30)

    def test_offene_sitzungen_vor_dem_herunterfahren_werden_angeboten(self):
        self.open = [self.claude(ID_A)]
        self.m.record_open_sessions(now=T_SHUTDOWN - 600)
        self.open = [self.claude(ID_A), self.claude(ID_B)]
        self.m.record_open_sessions(now=T_SHUTDOWN - 60)
        self.open = []
        self.neustart()
        items = self.m.restore_candidates()
        self.assertEqual([i["id"] for i in items], [ID_A, ID_B])
        self.assertIn(f"claude --resume {ID_A}", items[0]["command"])
        self.assertIn(self.work, items[0]["command"])

    def test_schliessen_aller_fenster_beim_herunterfahren_zaehlt_nicht(self):
        self.open = [self.claude(ID_A), self.claude(ID_B)]
        self.m.record_open_sessions(now=T_SHUTDOWN - 120)
        self.open = []  # Omarchy schliesst alle Fenster 2 s vor dem Ausschalten
        self.m.record_open_sessions(now=T_SHUTDOWN - 2)
        self.neustart()
        self.assertEqual(len(self.m.restore_candidates()), 2)

    def test_von_hand_geschlossene_sitzung_fehlt(self):
        self.open = [self.claude(ID_A), self.claude(ID_B)]
        self.m.record_open_sessions(now=T_SHUTDOWN - 3600)
        self.open = [self.claude(ID_A)]
        self.m.record_open_sessions(now=T_SHUTDOWN - 900)
        self.open = []
        self.neustart()
        self.assertEqual([i["id"] for i in self.m.restore_candidates()], [ID_A])

    def test_laufende_oder_schon_fortgesetzte_sitzungen_entfallen(self):
        self.open = [self.claude(ID_A), self.claude(ID_B)]
        self.m.record_open_sessions(now=T_SHUTDOWN - 60)
        self.open = []
        self.neustart()
        self.transkript(ID_A, T_BOOT + 100)  # nach dem Neustart fortgesetzt und wieder geschlossen
        self.open = [self.claude(ID_B)]     # laeuft gerade
        self.assertEqual(self.m.restore_candidates(), [])

    def test_ohne_neustart_nichts(self):
        self.open = [self.claude(ID_A)]
        self.m.record_open_sessions(now=T_SHUTDOWN - 60)
        self.open = []
        self.m.record_open_sessions(now=T_SHUTDOWN - 30)
        self.assertEqual(self.m.restore_candidates(), [])

    def test_unsichere_eintraege_werden_verworfen(self):
        self.open = [self.claude("-rf"), self.claude(ID_A, cwd="/tmp/x"), self.claude(ID_B, cwd="/etc"),
                     {"agent": "sh", "account": "", "id": ID_A, "cwd": self.work}]
        self.m.record_open_sessions(now=T_SHUTDOWN - 60)
        self.open = []
        self.neustart()
        self.assertEqual(self.m.restore_candidates(), [])

    def test_schreibt_nur_bei_aenderung_und_privat(self):
        self.open = [self.claude(ID_A)]
        self.m.record_open_sessions(now=T_SHUTDOWN - 120)
        mtime = self.m.RESTORE_STATE.stat().st_mtime_ns
        self.m.record_open_sessions(now=T_SHUTDOWN - 60)
        self.assertEqual(self.m.RESTORE_STATE.stat().st_mtime_ns, mtime)
        self.assertEqual(stat.S_IMODE(self.m.RESTORE_STATE.stat().st_mode), 0o600)
        self.assertEqual(len(json.loads(self.m.RESTORE_STATE.read_text())["states"]), 1)

    def test_hoechstens_zehn(self):
        ids = [f"{n:08d}-aaaa-4aaa-8aaa-aaaaaaaaaaaa" for n in range(14)]
        for sid in ids:
            self.transkript(sid, T_SHUTDOWN - 5)
        self.open = [self.claude(sid) for sid in ids]
        self.m.record_open_sessions(now=T_SHUTDOWN - 60)
        self.open = []
        self.neustart()
        self.assertEqual(len(self.m.restore_candidates()), self.m.RESTORE_LIMIT)

    def test_codex_mit_konto(self):
        rollout = Path(self.home, ".codex/sessions/2026/11/30/rollout-2026-11-30T10-00-00-x.jsonl")
        rollout.parent.mkdir(parents=True)
        rollout.write_text("{}\n")
        os.utime(rollout, (T_SHUTDOWN - 30, T_SHUTDOWN - 30))
        self.open = [{"agent": "codex", "account": "main", "id": ID_X, "cwd": self.work, "file": str(rollout)},
                     {"agent": "codex", "account": "gibtsnicht", "id": ID_B, "cwd": self.work, "file": str(rollout)}]
        self.m.record_open_sessions(now=T_SHUTDOWN - 60)
        self.open = []
        self.neustart()
        items = self.m.restore_candidates()
        self.assertEqual([i["id"] for i in items], [ID_X])
        self.assertIn(f"resume {ID_X}", items[0]["command"])
        self.assertIn("CODEX_HOME=", items[0]["command"])


class OffeneSitzungenTest(unittest.TestCase):
    """open_sessions selbst: Claude ueber sessions/*.json mit lebender PID."""

    def test_claude_nur_interaktiv_und_lebend(self):
        home = temp_home()
        try:
            with mock.patch.dict(os.environ, {"HOME": home, "CLAUDE_CONFIG_DIR": os.path.join(home, ".claude")}):
                m = lade(home)
                m.codex_open_files = lambda: {}
                d = Path(home, ".claude/sessions")
                d.mkdir(parents=True)
                (d / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": ID_A, "cwd": home, "kind": "interactive"}))
                (d / "2.json").write_text(json.dumps({"pid": 2**22 + 7, "sessionId": ID_B, "cwd": home, "kind": "interactive"}))
                (d / "3.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": ID_X, "cwd": home, "kind": "sdk"}))
                self.assertEqual([i["id"] for i in m.open_sessions()], [ID_A])
        finally:
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
