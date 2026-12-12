from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="Talent Market Scout", version="0.1.0")


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


@app.get("/health")
async def health() -> HealthResponse:
    return HealthResponse()
