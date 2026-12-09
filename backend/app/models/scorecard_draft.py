"""按赛事保存记分纸草稿；工作簿原样存放，配置只存小型 JSON。"""
from sqlalchemy import BigInteger, CheckConstraint, Column, ForeignKey, Integer, JSON, LargeBinary, String

from app.database import Base


class ScorecardDraft(Base):
    __tablename__ = "scorecard_drafts"
    __table_args__ = (CheckConstraint("revision > 0", name="ck_scorecard_drafts_revision"),)

    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    revision = Column(BigInteger, nullable=False)
    groups = Column(JSON, nullable=False)
    station_filename = Column(String(255))
    team_filename = Column(String(255))
    station_data = Column(LargeBinary)
    team_data = Column(LargeBinary)
