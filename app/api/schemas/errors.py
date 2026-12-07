"""서버 협의 010(Accepted)의 AI 공통 오류 본문.

오류 code 목록과 HTTP status 분류는 아직 정해지지 않았으므로 여기서 값을 정의하지 않는다.
"""

from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr


class ErrorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: StrictStr
    message: StrictStr
    retryable: StrictBool
    requestId: StrictStr
