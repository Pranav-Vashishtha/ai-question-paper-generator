from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


class Syllabus(Base):
    __tablename__ = "syllabi"

    id = Column(Integer, primary_key=True, index=True)
    subject = Column(String(255), nullable=False)
    raw_text = Column(Text, default="")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    units = relationship("Unit", back_populates="syllabus")
    questions = relationship("Question", back_populates="syllabus")
    blueprints = relationship("Blueprint", back_populates="syllabus")


class Unit(Base):
    __tablename__ = "units"

    id = Column(Integer, primary_key=True, index=True)
    syllabus_id = Column(Integer, ForeignKey("syllabi.id"), nullable=False)
    name = Column(String(255), nullable=False)
    description = Column(Text, default="")

    syllabus = relationship("Syllabus", back_populates="units")
    topics = relationship("Topic", back_populates="unit")


class Topic(Base):
    __tablename__ = "topics"

    id = Column(Integer, primary_key=True, index=True)
    unit_id = Column(Integer, ForeignKey("units.id"), nullable=False)
    name = Column(String(255), nullable=False)
    description = Column(Text, default="")

    unit = relationship("Unit", back_populates="topics")


class Question(Base):
    __tablename__ = "questions"

    id = Column(Integer, primary_key=True, index=True)
    syllabus_id = Column(Integer, ForeignKey("syllabi.id"), nullable=True)
    owner_id = Column(String(64), nullable=True, index=True)
    subject = Column(String(255), default="")
    question_text = Column(Text, nullable=False)
    question_type = Column(String(64), default="SHORT_ANSWER")
    marks = Column(Integer, default=1)
    unit = Column(String(255), default="")
    topic = Column(String(255), default="")
    difficulty = Column(String(32), default="MEDIUM")
    bloom_level = Column(String(32), default="UNDERSTAND")
    source = Column(String(255), default="generated")
    options = Column(JSON, default=list)
    correct_answer = Column(Text, default="")
    explanation = Column(Text, default="")
    validation_status = Column(String(32), default="pending")
    metadata_json = Column("metadata", JSON, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    syllabus = relationship("Syllabus", back_populates="questions")


class Blueprint(Base):
    __tablename__ = "blueprints"

    id = Column(Integer, primary_key=True, index=True)
    syllabus_id = Column(Integer, ForeignKey("syllabi.id"), nullable=True)
    name = Column(String(255), default="Blueprint")
    total_marks = Column(Integer, default=0)
    question_count = Column(Integer, default=0)
    config = Column(JSON, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    syllabus = relationship("Syllabus", back_populates="blueprints")


class Paper(Base):
    __tablename__ = "papers"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(String(64), nullable=True, index=True)
    blueprint_id = Column(Integer, ForeignKey("blueprints.id"), nullable=True)
    title = Column(String(255), default="Question Paper")
    subject = Column(String(255), default="")
    semester = Column(String(64), default="")
    total_marks = Column(Integer, default=0)
    question_count = Column(Integer, default=0)
    fallback_used = Column(Boolean, default=False)
    payload = Column(JSON, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class WorkflowSession(Base):
    __tablename__ = "workflow_sessions"

    sid = Column(String(64), primary_key=True)
    data = Column(Text, default="{}")
    expires_at = Column(DateTime, nullable=False, index=True)


class SyllabusParseCache(Base):
    __tablename__ = "syllabus_parse_cache"

    key = Column(String(64), primary_key=True)
    subject = Column(String(255), default="")
    parse_result = Column(JSON, nullable=False)
    parse_method = Column(String(32), nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    expires_at = Column(DateTime, nullable=False, index=True)


