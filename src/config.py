"""Configuration layer for Night Manager.

Centralizes environment secrets (via pydantic-settings) and operational
scheduling parameters (via rules.yaml) so no magic constants or credentials
are embedded in business logic.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    hotel_api_base: str = "https://pms.example.com/api/hotel/v1"
    hotel_api_key: SecretStr = SecretStr("")

    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = "openai/gpt-oss-120b"
    llm_timeout_seconds: float = 3.5

    night_manager_db: Path = Path("logs/night_manager.db")
    night_manager_log_dir: Path = Path("logs")
    night_manager_dry_run: bool = False


class MatchingWeights(BaseModel):
    """Penalty weights used by the min-cost room assignment solver."""

    type_excess_step: float = 15.0
    scarce_family_penalty: float = 10.0
    scarce_floor1_penalty: float = 8.0
    soft_comment_violation: float = 25.0
    dirtiness_delay_per_min: float = 0.5
    move_inhouse_penalty: float = 1000.0


class HorizonRules(BaseModel):
    """Timing horizons and operational buffers in hotel minutes or real seconds."""

    assign_commit_horizon_hotel_min: int = 60
    clean_buffer_hotel_min: int = 10
    clean_duration_hotel_min: int = 30
    clean_sla_hotel_min: int = 240
    repair_duration_hotel_min: int = 45
    repair_sla_hotel_min: int = 120
    normal_reply_sla_hotel_min: int = 120
    safety_reply_sla_hotel_min: int = 30
    guest_wait_limit_hotel_min: int = 30
    notice_auto_exec_margin_ratio: float = 0.20


class PollingRules(BaseModel):
    """Request budget cadence across background pollers."""

    max_req_per_sec: float = 4.0
    events_poll_real_sec: float = 2.0
    rooms_poll_real_sec: float = 3.0
    bookings_poll_hotel_min: int = 60


class SafetyKeywords(BaseModel):
    """Multilingual safety and refund detection terms for deterministic fast paths."""

    safety_terms: list[str] = Field(
        default_factory=lambda: [
            "injury",
            "injured",
            "hurt",
            "bleeding",
            "blood",
            "fire",
            "smoke",
            "gas",
            "carbon monoxide",
            "fall",
            "fell",
            "can't breathe",
            "cannot breathe",
            "breathing",
            "unsafe",
            "locked in",
            "trapped",
            "threat",
            "emergency",
            "ambulance",
            "hospital",
            "electric shock",
            "sparks",
            "burning",
            "burning smell",
            "smell burning",
            "overheating",
            "short circuit",
            "chest pain",
            "unconscious",
            "fuego",
            "humo",
            "sangre",
            "herido",
            "ayuda",
            "socorro",
            "emergencia",
            "incendie",
            "fumee",
            "blesse",
            "urgence",
            "saigne",
            "tombée",
            "tombee",
            "feuer",
            "rauch",
            "blut",
            "notfall",
            "hilfe",
        ]
    )
    refund_forbidden_phrases: list[str] = Field(
        default_factory=lambda: [
            "refund",
            "reimburse",
            "reimbursement",
            "money back",
            "cash back",
            "compensat",
            "credit to your",
            "room credit",
            "account credit",
            "voucher",
            "discount",
            "waive",
            "waived",
            "free night",
            "complimentary night",
            "partial charge",
            "adjust your bill",
            "we will pay",
            "we'll pay",
            "cover the cost",
            "reembolso",
            "remboursement",
            "erstattung",
        ]
    )


class RulesConfig(BaseModel):
    """Hot-reloadable operational rules loaded from `rules.yaml`."""

    weights: MatchingWeights = Field(default_factory=MatchingWeights)
    horizons: HorizonRules = Field(default_factory=HorizonRules)
    polling: PollingRules = Field(default_factory=PollingRules)
    keywords: SafetyKeywords = Field(default_factory=SafetyKeywords)
    default_mode: Literal["LIVE", "DRY_RUN"] = "LIVE"


def load_rules(path: Path = Path("rules.yaml")) -> RulesConfig:
    """Load and validate operational rules from YAML, falling back to defaults if absent."""
    if not path.exists():
        return RulesConfig()
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return RulesConfig()
    return RulesConfig.model_validate(raw)
