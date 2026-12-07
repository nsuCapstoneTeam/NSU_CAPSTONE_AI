"""Audio Embedding 등록·상태 조회 응답 본문(서버 협의 019 1-1, PR #335 형식).

PROPOSED: 등록 응답의 generationProfileSha256 필수 여부와 상태 응답의 세부 필드는 019 §2 제안이다.
"""

from typing import Literal

from pydantic import BaseModel


class AudioRegistrationResponse(BaseModel):
    musicId: str
    audioRevision: int
    sourceSha256: str
    generationProfileSha256: str
    state: Literal['ready']


class AudioFailure(BaseModel):
    kind: str
    reason: str | None


class AudioStatusResponse(BaseModel):
    musicId: str
    audioRevision: int
    generationProfileSha256: str
    sourceSha256: str | None
    state: Literal['ready', 'processing', 'failed', 'deleted']
    startedAt: str | None
    finishedAt: str | None
    failure: AudioFailure | None
    # failed일 때만 값이 있다. 저장된 failure reason으로 판정한다.
    retryable: bool | None
