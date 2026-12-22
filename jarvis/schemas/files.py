from pydantic import BaseModel, Field


class FileParseSchema(BaseModel):
    """Schema for parsing structured local or Telegram-uploaded files (.xmind, .pdf, .docx, .xlsx, .csv, .json, code)."""
    file_path: str = Field(
        ...,
        description="Absolute or workspace-relative path to the target file (e.g. 'data/uploads/diagram.xmind')."
    )
    max_chars: int = Field(
        default=12000,
        ge=200,
        le=60000,
        description="Maximum character budget for serialized output."
    )


class ClipboardReadSchema(BaseModel):
    """Schema for reading the current text contents of the Windows OS clipboard."""
    max_chars: int = Field(
        default=4000,
        ge=100,
        le=20000,
        description="Maximum character length to return from clipboard text."
    )
