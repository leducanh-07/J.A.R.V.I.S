from pydantic import BaseModel, Field


class AppLaunchSchema(BaseModel):
    """Schema for launching or opening any desktop application on Windows."""
    app_name: str = Field(
        ...,
        description="Name of the application to open, launch, or start (e.g. 'Spotify', 'Chrome', 'Discord', 'Notepad', 'Calculator', 'VS Code', 'Settings', 'Telegram')."
    )
