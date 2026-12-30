"""SQLite persistence via SQLAlchemy 2.0 for CAD model sessions and version trees."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class SessionRow(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), default="Untitled CAD Part")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VersionRow(Base):
    __tablename__ = "versions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    parent_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version_index: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(255), default="part")
    operation: Mapped[str] = mapped_column(String(32), default="build")
    status: Mapped[str] = mapped_column(String(32), default="ok")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    script_path: Mapped[str] = mapped_column(Text, default="")
    sketch_id: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    design_spec_json: Mapped[str] = mapped_column(Text, default="{}")
    params_meta_json: Mapped[str] = mapped_column(Text, default="{}")
    resolved_params_json: Mapped[str] = mapped_column(Text, default="{}")
    timeline_steps_json: Mapped[str] = mapped_column(Text, default="[]")
    inspect_json: Mapped[str] = mapped_column(Text, default="{}")
    spec_alignment_json: Mapped[str] = mapped_column(Text, default="{}")
    artifacts_json: Mapped[str] = mapped_column(Text, default="{}")
    warnings_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VersionInfo(BaseModel):
    id: str
    session_id: str
    parent_version_id: str | None = None
    version_index: int
    name: str
    operation: str
    status: str
    error_message: str | None = None
    script_path: str = ""
    sketch_id: str | None = None
    design_spec: dict[str, Any] = Field(default_factory=dict)
    params_meta: dict[str, dict[str, Any]] = Field(default_factory=dict)
    resolved_params: dict[str, float | int] = Field(default_factory=dict)
    timeline_steps: list[dict[str, Any]] = Field(default_factory=list)
    inspect_report: dict[str, Any] = Field(default_factory=dict)
    spec_alignment: dict[str, Any] = Field(default_factory=dict)
    artifacts: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    created_at: datetime


class SessionInfo(BaseModel):
    id: str
    title: str
    created_at: datetime
    updated_at: datetime
    versions: list[VersionInfo] = Field(default_factory=list)


def _loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    return json.loads(raw)


def _row_to_version(row: VersionRow) -> VersionInfo:
    return VersionInfo(
        id=row.id,
        session_id=row.session_id,
        parent_version_id=row.parent_version_id,
        version_index=row.version_index,
        name=row.name,
        operation=row.operation,
        status=row.status,
        error_message=row.error_message,
        script_path=row.script_path,
        sketch_id=row.sketch_id,
        design_spec=_loads(row.design_spec_json, {}),
        params_meta=_loads(row.params_meta_json, {}),
        resolved_params=_loads(row.resolved_params_json, {}),
        timeline_steps=_loads(row.timeline_steps_json, []),
        inspect_report=_loads(row.inspect_json, {}),
        spec_alignment=_loads(row.spec_alignment_json, {}),
        artifacts=_loads(row.artifacts_json, {}),
        warnings=_loads(row.warnings_json, []),
        created_at=row.created_at,
    )


class SessionRepository:
    """Repository for CAD model sessions and version snapshots."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(
            f"sqlite:///{self.db_path.as_posix()}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(self.engine)
        self._ensure_migrations()
        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    def _ensure_migrations(self) -> None:
        with self.engine.begin() as conn:
            cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(versions)")).fetchall()
            }
            if "sketch_id" not in cols:
                conn.execute(text("ALTER TABLE versions ADD COLUMN sketch_id VARCHAR(64)"))

    def _db(self) -> Session:
        return self._session_factory()

    def create_session(
        self,
        title: str = "Untitled CAD Part",
        session_id: str | None = None,
    ) -> SessionInfo:
        now = datetime.now(UTC)
        sid = session_id or uuid.uuid4().hex[:12]
        row = SessionRow(id=sid, title=title, created_at=now, updated_at=now)
        with self._db() as db:
            db.add(row)
            db.commit()
        return SessionInfo(id=sid, title=title, created_at=now, updated_at=now, versions=[])

    def get_session(self, session_id: str) -> SessionInfo | None:
        with self._db() as db:
            row = db.get(SessionRow, session_id)
            if row is None:
                return None
            versions = (
                db.query(VersionRow)
                .filter(VersionRow.session_id == session_id)
                .order_by(VersionRow.version_index.asc())
                .all()
            )
            return SessionInfo(
                id=row.id,
                title=row.title,
                created_at=row.created_at,
                updated_at=row.updated_at,
                versions=[_row_to_version(v) for v in versions],
            )

    def list_sessions(self, limit: int = 20) -> list[SessionInfo]:
        with self._db() as db:
            rows = (
                db.query(SessionRow)
                .order_by(SessionRow.updated_at.desc())
                .limit(limit)
                .all()
            )
            results: list[SessionInfo] = []
            for r in rows:
                versions = (
                    db.query(VersionRow)
                    .filter(VersionRow.session_id == r.id)
                    .order_by(VersionRow.version_index.asc())
                    .all()
                )
                results.append(
                    SessionInfo(
                        id=r.id,
                        title=r.title,
                        created_at=r.created_at,
                        updated_at=r.updated_at,
                        versions=[_row_to_version(v) for v in versions],
                    )
                )
            return results

    def save_version(
        self,
        *,
        version_id: str,
        session_id: str,
        parent_version_id: str | None,
        name: str,
        operation: str,
        status: str,
        error_message: str | None,
        script_path: str,
        sketch_id: str | None = None,
        design_spec: dict[str, Any],
        params_meta: dict[str, dict[str, Any]],
        resolved_params: dict[str, float | int],
        timeline_steps: list[dict[str, Any]],
        inspect_report: dict[str, Any],
        spec_alignment: dict[str, Any],
        artifacts: dict[str, str],
        warnings: list[str],
    ) -> VersionInfo:
        now = datetime.now(UTC)
        with self._db() as db:
            sess = db.get(SessionRow, session_id)
            if sess is None:
                raise KeyError(f"Session not found: {session_id}")
            existing_count = (
                db.query(VersionRow).filter(VersionRow.session_id == session_id).count()
            )
            row = VersionRow(
                id=version_id,
                session_id=session_id,
                parent_version_id=parent_version_id,
                version_index=existing_count + 1,
                name=name,
                operation=operation,
                status=status,
                error_message=error_message,
                script_path=script_path,
                sketch_id=sketch_id,
                design_spec_json=json.dumps(design_spec, ensure_ascii=False),
                params_meta_json=json.dumps(params_meta, ensure_ascii=False),
                resolved_params_json=json.dumps(resolved_params, ensure_ascii=False),
                timeline_steps_json=json.dumps(timeline_steps, ensure_ascii=False),
                inspect_json=json.dumps(inspect_report, ensure_ascii=False),
                spec_alignment_json=json.dumps(spec_alignment, ensure_ascii=False),
                artifacts_json=json.dumps(artifacts, ensure_ascii=False),
                warnings_json=json.dumps(warnings, ensure_ascii=False),
                created_at=now,
            )
            sess.updated_at = now
            db.add(row)
            db.commit()
            return _row_to_version(row)

    def get_version(self, session_id: str, version_id: str) -> VersionInfo | None:
        with self._db() as db:
            row = (
                db.query(VersionRow)
                .filter(VersionRow.session_id == session_id, VersionRow.id == version_id)
                .one_or_none()
            )
            return _row_to_version(row) if row is not None else None
