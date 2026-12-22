from typing import Literal, Optional
from pydantic import BaseModel, Field


class MediaPlaySchema(BaseModel):
    """Schema for playing media tracks, playlists, or videos on Spotify or YouTube."""
    query: Optional[str] = Field(
        default="",
        description="The name of the song, artist, playlist, or video query (e.g. 'Starboy', 'Charlie Puth'). If left empty, opens or resumes playback on the platform."
    )
    platform: Literal["spotify", "youtube"] = Field(
        default="spotify",
        description="Streaming service to play media on. Use 'spotify' for songs, artists, or music playlists; use 'youtube' for videos or general video searches."
    )
    item_type: Literal["song", "playlist", "artist", "album"] = Field(
        default="song",
        description="Type of media item requested."
    )


class MediaControlSchema(BaseModel):
    """Schema for media playback controls (play/pause/next/previous)."""
    action: Literal["toggle", "pause", "resume", "next", "previous"] = Field(
        ...,
        description="Playback control action: 'toggle' (play/pause toggle), 'pause', 'resume', 'next' (skip to next track), 'previous' (previous track)."
    )
