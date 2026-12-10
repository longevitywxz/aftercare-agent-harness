import hashlib
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from sqlalchemy import (
    MetaData,
    Table,
    Column,
    Integer,
    String,
    Text,
    JSON,
    Float,
    Boolean,
    create_engine,
    inspect,
    select,
    insert,
    UniqueConstraint,
)
from sqlalchemy.pool import StaticPool

metadata = MetaData()
users = Table(
    "ht_user",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("username", String(80), unique=True),
    Column("password_hash", String(256)),
)
tickets = Table(
    "ht_ticket",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("owner_id", Integer, nullable=False),
    Column("title", String(120)),
    Column("device_model", String(100)),
    Column("software_version", String(60)),
    Column("device_family", String(24), nullable=False, server_default="learning"),
    Column("connection_type", String(16), nullable=False, server_default=""),
    Column("client_platform", String(16), nullable=False, server_default=""),
    Column("error_code", String(40), nullable=False, server_default=""),
    Column("description", Text),
    Column("status", String(20)),
    Column("version", Integer, nullable=False),
    Column("active_event_id", String(40)),
    Column("assigned_team", String(100)),
    Column("resolution", Text),
    Column("created_at", String(40)),
    Column("updated_at", String(40)),
)
events = Table(
    "ht_event",
    metadata,
    Column("id", String(40), primary_key=True),
    Column("ticket_id", Integer, nullable=False),
    Column("ticket_version", Integer),
    Column("snapshot", JSON),
    Column("status", String(24)),
    Column("attempts", Integer, default=0),
    Column("worker_token", String(40)),
    Column("lease_until", Float(53), default=0),
    Column("next_at", Float(53), default=0),
    Column("first_started_at", Float(53)),
    Column("model_calls", Integer, default=0),
    Column("tool_calls", Integer, default=0),
    Column("trace", JSON),
    Column("raw_outputs", JSON),
    Column("result", JSON),
    Column("error", JSON),
    Column("created_at", String(40)),
    Column("updated_at", String(40)),
)
outbox = Table(
    "ht_outbox",
    metadata,
    Column("id", String(40), primary_key=True),
    Column("payload", JSON),
    Column("status", String(20)),
    Column("attempts", Integer, default=0),
    Column("claim_token", String(40)),
    Column("lease_until", Float(53), default=0),
    Column("next_at", Float(53), default=0),
    Column("error", Text),
)
completions = Table(
    "ht_completion",
    metadata,
    Column("event_id", String(40), primary_key=True),
    Column("stage", String(40), primary_key=True),
    Column("outcome", String(24)),
    Column("created_at", String(40)),
)
queue_messages = Table(
    "ht_local_queue",
    metadata,
    Column("id", String(40), primary_key=True),
    Column("event_id", String(40)),
    Column("state", String(16)),
    Column("lease_until", Float(53)),
    Column("created_at", String(40)),
)
idempotency = Table(
    "ht_request",
    metadata,
    Column("key", String(64), primary_key=True),
    Column("input_hash", String(64)),
    Column("response", JSON),
)
activity = Table(
    "ht_activity",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("ticket_id", Integer),
    Column("action", String(40)),
    Column("message", Text),
    Column("created_at", String(40)),
)
knowledge = Table(
    "ht_knowledge",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("ticket_id", Integer),
    Column("owner_id", Integer),
    Column("title", String(120)),
    Column("content", Text),
    Column("problem_context", Text),
    Column("resolution_text", Text),
    Column("status", String(20)),
    Column("version", Integer),
    Column("index_status", String(20)),
    Column("index_signature", String(64)),
    Column("index_error", Text),
    Column("reviewed_by", Integer),
    Column("created_at", String(40)),
)
paper_memory_cards = Table(
    "ht_paper_memory_card",
    metadata,
    Column("owner_id", Integer, primary_key=True),
    Column("entries", JSON, nullable=False),
)
skills = Table(
    "ht_skill",
    metadata,
    Column("key", String(40), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("title", String(120)),
    Column("summary", String(300)),
    Column("content", Text),
    Column("published", Boolean),
)
workers = Table(
    "ht_worker",
    metadata,
    Column("id", String(80), primary_key=True),
    Column("heartbeat_at", Float(53)),
    Column("error", Text),
)


def now():
    return datetime.now(timezone.utc).isoformat()


def hash_password(password, salt=None):
    salt = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), 120000
    ).hex()
    return salt + ":" + digest


class Database:
    def __init__(self, url):
        if url.startswith("sqlite:///") and ":memory:" not in url:
            Path(url.removeprefix("sqlite:///")).parent.mkdir(
                parents=True, exist_ok=True
            )
        kw = {"pool_pre_ping": True}
        if url.startswith("sqlite:"):
            kw["connect_args"] = {"check_same_thread": False, "timeout": 15}
            if ":memory:" in url:
                kw["poolclass"] = StaticPool
        self.engine = create_engine(url, **kw)

    def init(self, settings):
        metadata.create_all(self.engine)
        fields = {
            "device_family": "VARCHAR(24) NOT NULL DEFAULT 'learning'",
            "connection_type": "VARCHAR(16) NOT NULL DEFAULT ''",
            "client_platform": "VARCHAR(16) NOT NULL DEFAULT ''",
            "error_code": "VARCHAR(40) NOT NULL DEFAULT ''",
        }
        with self.engine.begin() as conn:
            present = {column["name"] for column in inspect(conn).get_columns("ht_ticket")}
            for name, definition in fields.items():
                if name not in present:
                    conn.exec_driver_sql(f"ALTER TABLE ht_ticket ADD COLUMN {name} {definition}")
        with self.engine.begin() as conn:
            if not conn.execute(
                select(users.c.id).where(users.c.username == settings.username)
            ).first():
                conn.execute(
                    insert(users).values(
                        username=settings.username,
                        password_hash=hash_password(settings.password),
                    )
                )
            if not conn.execute(select(knowledge.c.id).limit(1)).first():
                for title, content in [
                    (
                        "教学经验：拍照搜题闪退",
                        "hm-pad拍照搜题闪退时，先记录系统与应用版本、剩余存储和复现步骤。可建议重启应用、清理非必要缓存；仍失败交应用支持。不要声称某版本一定已修复。",
                    ),
                    (
                        "教学经验：网络与课程卡顿",
                        "课程加载或联网异常时，先核对其他设备和其他网络是否正常，再检查Wi-Fi信号。不要要求提供Wi-Fi密码。仍失败交网络支持。",
                    ),
                    (
                        "教学经验：账号问题",
                        "登录失败时核对账号及错误提示，检查大小写。不要索要密码、验证码或替用户重置账号。无法确认时交账号支持。",
                    ),
                ]:
                    conn.execute(
                        insert(knowledge).values(
                            ticket_id=None,
                            owner_id=None,
                            title=title,
                            content=content,
                            status="APPROVED",
                            version=1,
                            index_status="PENDING",
                            created_at=now(),
                        )
                    )
            for key, title, body in [
                (
                    "APP",
                    "应用故障排查",
                    "先确认影响功能与复现条件，记录版本；只建议可逆的检查。不得声称已更新或已修复，避免清空学习记录。",
                ),
                (
                    "NETWORK",
                    "网络故障排查",
                    "确认网络范围，检查其他设备与备用网络，不索要密码。无法确认则人工核实。",
                ),
                (
                    "ACCOUNT",
                    "账号故障排查",
                    "只询问错误提示和发生场景，不索要密码、验证码，不执行账号写操作。",
                ),
                (
                    "HARDWARE",
                    "硬件故障处理",
                    "先确认安全情况；不指导拆机，不承诺换货或保修资格，交硬件支持。",
                ),
            ]:
                if not conn.execute(
                    select(skills.c.key).where(
                        skills.c.key == key, skills.c.version == 1
                    )
                ).first():
                    conn.execute(
                        insert(skills).values(
                            key=key,
                            version=1,
                            title=title,
                            summary=title + "的教学SOP",
                            content=self._skill_content(key, body),
                            published=True,
                        )
                    )

    @staticmethod
    def _skill_content(key, fallback):
        source = Path(__file__).parent / "skills" / key / "v1" / "SKILL.md"
        return source.read_text(encoding="utf-8") if source.is_file() else fallback


provider_calls = Table(
    "ht_provider_call",
    metadata,
    Column("id", String(40), primary_key=True),
    Column("event_id", String(40), nullable=False),
    Column("agent", String(40)),
    Column("service", String(40)),
    Column("status", String(24)),
    Column("created_at", String(40)),
    Column("updated_at", String(40)),
)
