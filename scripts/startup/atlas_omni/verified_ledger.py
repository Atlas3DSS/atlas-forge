"""Monotonic, hash-chained Verified Ledger store for Atlas Forge (Built on Blender).

Implements contract: atlas-verified-ledger/v1 (contracts/ledger_checkpoint.schema.json)
and aligns field-for-field with atlas_ui_schema.json (ledger_strip.model.checkpoint_fields).

Rules:
- Append-only: checkpoints are never deleted or mutated.
- Undo/redo/click move head_sequence without truncating history.
- Acting from an earlier head appends sequence = max_sequence + 1 with restored_from = <ancestor_id>.
- Monotonic commit-or-keep: automated proposals that fail hard invariants or regress score never
  overwrite a verified head (recorded as verification='failed' for audit while head stays on the
  verified checkpoint).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any


GENESIS_HASH = "0" * 64
VALID_CHANNELS = frozenset({"voice", "text", "sketch", "reference", "trellis", "repair", "manual", "restore"})
VALID_STATES = frozenset({"verified", "unverified", "failed"})


def _canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _compute_chain_hash(prev_hash: str, payload: dict[str, Any]) -> str:
    h = hashlib.sha256()
    h.update(prev_hash.encode("ascii"))
    h.update(b"\n")
    h.update(_canonical_json(payload))
    return h.hexdigest()


def _atomic_write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(f"{path.name}.tmp")
    raw = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8") + b"\n"
    with open(tmp, "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


@dataclass(frozen=True)
class ProposalOutcome:
    accepted: bool
    checkpoint: dict[str, Any]
    active_head: dict[str, Any]
    reason: str


class AtlasVerifiedLedger:
    """SQLite + append-only JSONL monotonic checkpoint ledger."""

    def __init__(self, ledger_dir: str | Path) -> None:
        self.root = Path(ledger_dir)
        self.snapshots_dir = self.root / "snapshots"
        self.db_path = self.root / "ledger.sqlite"
        self.jsonl_path = self.root / "ledger.jsonl"
        self.head_path = self.root / "head.json"
        self.root.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "AtlasVerifiedLedger":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _init_db(self) -> None:
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS checkpoints (
                sequence INTEGER PRIMARY KEY,
                id TEXT NOT NULL UNIQUE,
                label TEXT NOT NULL,
                thumbnail TEXT,
                created_at TEXT NOT NULL,
                source_channel TEXT NOT NULL,
                verification TEXT NOT NULL,
                restored_from TEXT,
                blend_path TEXT,
                scene_sha256 TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                chain_hash TEXT NOT NULL,
                snapshot_dir TEXT NOT NULL,
                action_count INTEGER NOT NULL DEFAULT 0,
                verification_report_json TEXT NOT NULL
            );
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ledger_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "sequence": int(row["sequence"]),
            "label": row["label"],
            "thumbnail": row["thumbnail"],
            "created_at": row["created_at"],
            "source_channel": row["source_channel"],
            "verification": row["verification"],
            "restored_from": row["restored_from"],
            "blend_path": row["blend_path"],
            "scene_sha256": row["scene_sha256"],
            "prev_hash": row["prev_hash"],
            "chain_hash": row["chain_hash"],
            "snapshot_dir": row["snapshot_dir"],
            "action_count": int(row["action_count"]),
            "verification_report": json.loads(row["verification_report_json"]),
        }

    def list_checkpoints(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM checkpoints ORDER BY sequence ASC").fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_checkpoint(self, checkpoint_id_or_seq: str | int) -> dict[str, Any] | None:
        if isinstance(checkpoint_id_or_seq, int):
            row = self._conn.execute("SELECT * FROM checkpoints WHERE sequence = ?", (checkpoint_id_or_seq,)).fetchone()
        else:
            row = self._conn.execute("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id_or_seq,)).fetchone()
        return self._row_to_dict(row) if row is not None else None

    def get_head(self) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT value FROM ledger_meta WHERE key = 'head_sequence'").fetchone()
        if row is None:
            return None
        return self.get_checkpoint(int(row["value"]))

    def _set_head_unlocked(self, sequence: int, checkpoint_id: str) -> None:
        self._conn.execute(
            "INSERT INTO ledger_meta(key, value) VALUES('head_sequence', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(sequence),),
        )
        _atomic_write_json(self.head_path, {"head_sequence": sequence, "head_id": checkpoint_id})

    def append_checkpoint(
        self,
        *,
        label: str,
        scene_sha256: str,
        source_channel: str = "text",
        verification: str = "unverified",
        verification_report: dict[str, Any] | None = None,
        blend_path: str | None = None,
        thumbnail: str | None = None,
        action_count: int = 1,
        advance_head: bool = True,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        if source_channel not in VALID_CHANNELS:
            raise ValueError(f"Invalid source_channel: {source_channel!r}")
        if verification not in VALID_STATES:
            raise ValueError(f"Invalid verification: {verification!r}")
        if len(scene_sha256) != 64:
            raise ValueError(f"scene_sha256 must be 64-char hex, got {scene_sha256!r}")

        tip_row = self._conn.execute("SELECT sequence, id, chain_hash FROM checkpoints ORDER BY sequence DESC LIMIT 1").fetchone()
        next_seq = 1 if tip_row is None else int(tip_row["sequence"]) + 1
        prev_hash = GENESIS_HASH if tip_row is None else str(tip_row["chain_hash"])

        head = self.get_head()
        restored_from: str | None = None
        if head is not None and tip_row is not None and head["sequence"] != int(tip_row["sequence"]):
            restored_from = head["id"]

        ts = created_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        report = verification_report or {}
        short_hash = hashlib.sha256(f"{next_seq}:{scene_sha256}:{ts}".encode("utf-8")).hexdigest()[:8]
        chk_id = f"chk-{next_seq:06d}-{short_hash}"
        snap_dir = self.snapshots_dir / chk_id
        snap_dir.mkdir(parents=True, exist_ok=True)
        rel_snap_dir = f"snapshots/{chk_id}"

        core_payload = {
            "id": chk_id,
            "sequence": next_seq,
            "label": label[:160],
            "thumbnail": thumbnail,
            "created_at": ts,
            "source_channel": source_channel,
            "verification": verification,
            "restored_from": restored_from,
            "blend_path": blend_path,
            "scene_sha256": scene_sha256,
            "snapshot_dir": rel_snap_dir,
            "action_count": int(action_count),
            "verification_report": report,
        }
        chain_hash = _compute_chain_hash(prev_hash, core_payload)
        record = {**core_payload, "prev_hash": prev_hash, "chain_hash": chain_hash}

        self._conn.execute(
            """
            INSERT INTO checkpoints(
                sequence, id, label, thumbnail, created_at, source_channel, verification,
                restored_from, blend_path, scene_sha256, prev_hash, chain_hash,
                snapshot_dir, action_count, verification_report_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                next_seq,
                chk_id,
                record["label"],
                thumbnail,
                ts,
                source_channel,
                verification,
                restored_from,
                blend_path,
                scene_sha256,
                prev_hash,
                chain_hash,
                rel_snap_dir,
                int(action_count),
                json.dumps(report, sort_keys=True, ensure_ascii=False),
            ),
        )
        if advance_head:
            self._set_head_unlocked(next_seq, chk_id)
        self._conn.commit()

        _atomic_write_json(snap_dir / "geometry_audit.json", report)
        with open(self.jsonl_path, "ab") as jf:
            jf.write(_canonical_json(record) + b"\n")
            jf.flush()
            os.fsync(jf.fileno())
        return record

    def move_head(self, checkpoint_id_or_seq: str | int) -> dict[str, Any]:
        target = self.get_checkpoint(checkpoint_id_or_seq)
        if target is None:
            raise KeyError(f"Unknown checkpoint: {checkpoint_id_or_seq!r}")
        self._set_head_unlocked(target["sequence"], target["id"])
        self._conn.commit()
        return target

    def save_mesh_snapshot(
        self,
        checkpoint_id: str,
        *,
        object_name: str,
        verts: list[tuple[float, float, float]],
        faces: list[tuple[int, ...]],
        matrix_world: list[list[float]] | None = None,
        geometry_sha256: str = "",
        extra: dict[str, Any] | None = None,
    ) -> Path:
        """Persist full mesh geometry & attributes (UVs, vertex groups, materials, smooth) for real /rollback."""
        ckpt = self.get_checkpoint(checkpoint_id)
        if ckpt is None:
            raise KeyError(f"Unknown checkpoint: {checkpoint_id!r}")
        snap_dir = self.root / ckpt["snapshot_dir"]
        snap_dir.mkdir(parents=True, exist_ok=True)
        out_path = snap_dir / "mesh_snapshot.json.gz"
        payload: dict[str, Any] = {
            "schema": "atlas-mesh-snapshot/v2",
            "checkpoint_id": checkpoint_id,
            "object_name": object_name,
            "geometry_sha256": geometry_sha256 or ckpt.get("scene_sha256", ""),
            "matrix_world": matrix_world,
            "verts": [[float(x), float(y), float(z)] for x, y, z in verts],
            "faces": [[int(i) for i in f] for f in faces],
        }
        if extra:
            payload.update(extra)
        tmp = out_path.with_name(f"{out_path.name}.tmp")
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        with gzip.open(tmp, "wb", compresslevel=6) as gz:
            gz.write(raw)
        os.replace(tmp, out_path)
        return out_path

    def load_mesh_snapshot(self, checkpoint_id_or_seq: str | int) -> dict[str, Any] | None:
        """Load the persisted mesh geometry snapshot for a checkpoint, if present."""
        ckpt = self.get_checkpoint(checkpoint_id_or_seq)
        if ckpt is None:
            return None
        snap_path = self.root / ckpt["snapshot_dir"] / "mesh_snapshot.json.gz"
        if not snap_path.is_file():
            return None
        with gzip.open(snap_path, "rb") as gz:
            return json.loads(gz.read().decode("utf-8"))

    def undo(self) -> dict[str, Any] | None:
        head = self.get_head()
        if head is None or head["sequence"] <= 1:
            return head
        return self.move_head(head["sequence"] - 1)

    def redo(self) -> dict[str, Any] | None:
        head = self.get_head()
        if head is None:
            return None
        nxt = self.get_checkpoint(head["sequence"] + 1)
        if nxt is None:
            return head
        return self.move_head(nxt["sequence"])

    def propose_and_commit_monotonic(
        self,
        *,
        label: str,
        scene_sha256: str,
        source_channel: str,
        audit_report: dict[str, Any],
        require_manifold: bool = True,
        require_watertight: bool = False,
        min_wall_mm_floor: float | None = None,
        allow_score_regression: bool = False,
        blend_path: str | None = None,
        action_count: int = 1,
    ) -> ProposalOutcome:
        """Commit-or-keep gate: never advances past a verified head on invariant failure or regression."""
        failures: list[str] = []
        if require_manifold and not audit_report.get("manifold", False):
            failures.append(f"non-manifold mesh (non_manifold_edges={audit_report.get('non_manifold_edges')})")
        if require_watertight and not audit_report.get("watertight", False):
            failures.append(f"not watertight (boundary_edges={audit_report.get('boundary_edges')})")
        if audit_report.get("floating_island_count", 0) > 0:
            failures.append(f"floating islands detected ({audit_report.get('floating_island_count')})")
        if min_wall_mm_floor is not None:
            mw = audit_report.get("min_wall_mm")
            if mw is None:
                failures.append(f"min_wall_mm unmeasured (fail-closed against floor {float(min_wall_mm_floor):.3f})")
            elif float(mw) < float(min_wall_mm_floor):
                failures.append(f"min_wall_mm {float(mw):.4f} < floor {float(min_wall_mm_floor):.4f}")

        head = self.get_head()
        head_is_verified = head is not None and head["verification"] == "verified"
        new_score = float(audit_report.get("score", 0.0))
        if not failures and head_is_verified and not allow_score_regression:
            prev_score = float(head["verification_report"].get("score", 0.0))
            if new_score + 1e-9 < prev_score:
                failures.append(f"monotonic score regression ({new_score:.4f} < {prev_score:.4f})")

        if failures:
            reason = "; ".join(failures)
            failed_report = {**audit_report, "failure_reason": reason}
            chk = self.append_checkpoint(
                label=label,
                scene_sha256=scene_sha256,
                source_channel=source_channel,
                verification="failed",
                verification_report=failed_report,
                blend_path=blend_path,
                action_count=action_count,
                advance_head=False,
            )
            active = self.get_head() or chk
            return ProposalOutcome(accepted=False, checkpoint=chk, active_head=active, reason=reason)

        ok_report = {**audit_report, "failure_reason": None}
        chk = self.append_checkpoint(
            label=label,
            scene_sha256=scene_sha256,
            source_channel=source_channel,
            verification="verified",
            verification_report=ok_report,
            blend_path=blend_path,
            action_count=action_count,
            advance_head=True,
        )
        return ProposalOutcome(accepted=True, checkpoint=chk, active_head=chk, reason="verified")

    def verify_chain(self) -> tuple[bool, list[str]]:
        """Recompute SHA-256 hash chain across SQLite and JSONL mirror."""
        errors: list[str] = []
        rows = self.list_checkpoints()
        expected_prev = GENESIS_HASH
        for idx, rec in enumerate(rows, start=1):
            if rec["sequence"] != idx:
                errors.append(f"sequence gap at index {idx}: got {rec['sequence']}")
            if rec["prev_hash"] != expected_prev:
                errors.append(f"prev_hash mismatch at seq {rec['sequence']}")
            core = {k: v for k, v in rec.items() if k not in ("prev_hash", "chain_hash")}
            expected_chain = _compute_chain_hash(rec["prev_hash"], core)
            if rec["chain_hash"] != expected_chain:
                errors.append(f"chain_hash tamper detected at seq {rec['sequence']}")
            expected_prev = rec["chain_hash"]

        if self.jsonl_path.exists():
            lines = [ln for ln in self.jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if len(lines) != len(rows):
                errors.append(f"JSONL length {len(lines)} != SQLite rows {len(rows)}")
            else:
                for rec, raw in zip(rows, lines):
                    parsed = json.loads(raw)
                    if parsed.get("chain_hash") != rec["chain_hash"]:
                        errors.append(f"JSONL chain_hash drift at seq {rec['sequence']}")
        return (len(errors) == 0), errors
