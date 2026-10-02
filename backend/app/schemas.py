from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

QuestionType = Literal[
    "MCQ",
    "VERY_SHORT_ANSWER",
    "SHORT_ANSWER",
    "LONG_ANSWER",
    "DESCRIPTIVE",
    "NUMERICAL",
    "PROBLEM_SOLVING",
    "CASE_BASED",
    "TRUE_FALSE",
]
Difficulty = Literal["EASY", "MEDIUM", "HARD"]
BloomLevel = Literal["REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE", "EVALUATE", "CREATE"]
ValidationStatus = Literal["valid", "invalid", "pending"]


class QuestionModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str | None = None
    question_text: str
    question_type: QuestionType
    marks: int = Field(default=1, gt=0)
    section_name: str = ""
    question_number: int | None = None
    unit: str = ""
    topic: str = ""
    difficulty: Difficulty = "MEDIUM"
    bloom_level: BloomLevel = "UNDERSTAND"
    is_alternative: bool = False
    choice_group_id: str | None = None
    source: str = "generated"
    subject: str = ""
    owner_id: str | None = None
    options: list[str] | None = None
    correct_answer: str | None = None
    explanation: str | None = None
    validation_status: ValidationStatus = "pending"
    metadata: dict[str, Any] = Field(default_factory=dict)


class SyllabusUnit(BaseModel):
    name: str
    description: str = ""
    topics: list[str] = Field(default_factory=list)


class SyllabusParseResult(BaseModel):
    subject: str
    units: list[SyllabusUnit] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    subtopics: list[str] = Field(default_factory=list)
    learning_objectives: list[str] = Field(default_factory=list)
    raw_text: str = ""
    parse_method: str = "fallback"


class BlueprintSection(BaseModel):
    name: str
    question_type: str = "MIXED"
    required_question_count: int = Field(
        default=0,
        validation_alias=AliasChoices("required_question_count", "question_count"),
    )
    marks_per_question: int = 1
    weightage: int = 0
    difficulty: str = "MIXED"
    bloom_level: str = "MIXED"
    internal_choice: bool = False
    choice_pair_count: int = 0

    @property
    def question_count(self) -> int:
        """Compatibility accessor for older callers."""
        return self.required_question_count


class BlueprintRequest(BaseModel):
    subject: str = ""
    institution: str = ""
    exam_name: str = ""
    academic_session: str = ""
    course_code: str = ""
    semester: str = ""
    exam_date: str = ""
    duration: str = ""
    instructions: list[str] = Field(default_factory=list)
    total_marks: int = 0
    number_of_sections: int | None = None
    number_of_questions: int | None = None
    sections: list[BlueprintSection] = Field(default_factory=list)
    unit_weightage: dict[str, int] = Field(default_factory=dict)
    topic_weightage: dict[str, int] = Field(default_factory=dict)
    difficulty_distribution: dict[str, int] = Field(default_factory=dict)
    bloom_distribution: dict[str, int] = Field(default_factory=dict)


class BlueprintValidationResult(BaseModel):
    is_valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class Slot(BaseModel):
    slot_id: int
    section_name: str
    unit: str
    question_type: QuestionType
    marks: int
    difficulty: Difficulty
    bloom_level: BloomLevel
    topic: str = ""
    is_alternative: bool = False
    choice_group_id: str | None = None


class QuestionGenerationRequest(BaseModel):
    subject: str
    syllabus: dict[str, Any]
    blueprint: BlueprintRequest
    question_count: int | None = None
    existing_questions: list[QuestionModel] = Field(default_factory=list)
    owner_id: str | None = None


class ValidationIssue(BaseModel):
    field: str
    message: str
    severity: str = "error"


class QuestionValidationResult(BaseModel):
    is_valid: bool
    issues: list[ValidationIssue] = Field(default_factory=list)


class PaperSection(BaseModel):
    title: str
    question_type: str = ""
    required_question_count: int = 0
    displayed_question_count: int = 0
    internal_choice_pair_count: int = 0
    required_marks: int = 0
    questions: list[QuestionModel] = Field(default_factory=list)


class PaperResponse(BaseModel):
    paper_id: str
    subject: str
    title: str
    total_marks: int
    target_total_marks: int = 0
    question_count: int
    required_question_count: int = 0
    displayed_question_count: int = 0
    institution: str = ""
    exam_name: str = ""
    academic_session: str = ""
    course_code: str = ""
    semester: str = ""
    exam_date: str = ""
    duration: str = ""
    instructions: list[str] = Field(default_factory=list)
    sections: list[PaperSection] = Field(default_factory=list)
    validation: dict[str, Any] = Field(default_factory=dict)


class PaperAssemblyRequest(BaseModel):
    blueprint: BlueprintRequest
    questions: list[QuestionModel]
    syllabus: dict[str, Any] = Field(default_factory=dict)


class HealthResponse(BaseModel):
    status: str = "ok"
    service: str = "question-paper-generator"


class ExportRequest(BaseModel):
    paper: dict[str, Any]
    export_format: Literal["pdf", "docx", "json"] = "pdf"
    file_name: str = "question-paper"
