from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Record:
    record_id: str
    target_id: str
    evaluated_at: Optional[str]
    level: Optional[str]
    version: str
    reason: Optional[str] = None
    publication_state: Optional[str] = None
    review_required: Optional[bool] = None
    score: Optional[float] = None
    proposed_level: Optional[str] = None
    proposed_score: Optional[float] = None
    pending_adoption: bool = False
    adoption: Optional[dict] = None

    def source(self):
        return {
            "record_id": self.record_id,
            "target_id": self.target_id,
            "evaluated_at": self.evaluated_at,
            "level": self.level,
            "effective_level": self.adoption["level"] if self.adoption else self.level,
            "proposed_level": self.proposed_level,
            "pending_adoption": self.pending_adoption,
            "adoption": self.adoption,
            "score": self.score,
            "proposed_score": self.proposed_score,
            "effective_score": self.adoption["score"] if self.adoption else self.score,
            "version": self.version,
            "publication_state": self.publication_state,
            "review_required": self.review_required,
        }


# The workbench only reads these invented records. Level values are demo labels.
RECORDS = (
    Record("sim-042-b", "T-042", "2026-12-09T10:30:00+08:00", "中", "042-b",
           "第二版模拟记录预置为中，用于演示同一目标的多次评估。"
           "该等级和理由均来自演示数据。"),
    Record("sim-042-a", "T-042", "2026-12-08T09:00:00+08:00", "低", "042-a",
           "第一版模拟记录预置为低，用于演示原评估和复核建议的并列展示。"),
    Record("sim-017-a", "T-017", "2026-12-08T08:00:00+08:00", "高", "017-a"),
)
RECORD_BY_ID = {record.record_id: record for record in RECORDS}
LEVELS = ("1", "2", "3", "4", "5")
