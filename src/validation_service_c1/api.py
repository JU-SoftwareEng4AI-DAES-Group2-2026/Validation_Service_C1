import logging
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from validation_service_c1 import chunk_service
from validation_service_c1.c2_forwarder import C2Forwarder

from .model_registry import load_model
from .schema import SensorBatch

logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(fastapi: FastAPI):
    # Load the unusual-condition model once at startup (N3), not per request.
    fastapi.state.model = load_model()
    timeout = httpx.Timeout(10.0, connect=3.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        fastapi.state.http_client = client
        fastapi.state.forwarder = None
        # Unset or empty C2_URL turns forwarding off; there is no default C2 address.
        c2_url = os.environ.get("C2_URL", "").strip()
        if c2_url:
            forwarder = C2Forwarder(client, c2_url)
            forwarder.start()
            fastapi.state.forwarder = forwarder
        else:
            logger.info("C2_URL is not set; forwarding to C2 is disabled")
        try:
            yield
        finally:
            # Stop the worker before the client closes.
            if fastapi.state.forwarder is not None:
                await fastapi.state.forwarder.stop()


app = FastAPI(title="F1 - Chunk Validation Service", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    """FAILURE 1 (422): the chunk does not match the schema, so M2 is never called.

    Turns FastAPI's raw error list into one readable line per problem, e.g.
    "record 1, field 'operating_mode': Input should be 'HIGH_LOAD', 'NORMAL', ..."
    """
    problems = []
    for err in exc.errors():
        loc = err["loc"]
        record_index = loc[2] if len(loc) >= 3 and loc[:2] == ("body", "records") and isinstance(loc[2], int) else None
        field = loc[-1] if loc and isinstance(loc[-1], str) else "body"
        where = f"record {record_index}, field '{field}'" if record_index is not None else f"'{field}'"
        problems.append(
            {
                "record_index": record_index,
                "field": str(field),
                "error_type": err["type"],
                "problem": f"{where}: {err['msg']}",
            }
        )

    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={
            "status": "rejected",
            "stage": "validation",
            "message": f"Chunk rejected: {len(problems)} validation error(s). Nothing was passed to M2.",
            "errors": problems,
        },
    )


@app.post("/v1/chunks")
async def receive_chunk(batch: SensorBatch, request: Request) -> dict:
    """F1: accept a chunk, validate it, pass it to M2 to impute missing values.

    1. FastAPI validates the body against SensorBatch (failure -> 422 above).
    2. The valid chunk goes to M2 (failure -> 500 below).
    3. On success, returns a summary plus the imputed records.
    """
    return chunk_service.receive_chunk(batch, request)


@app.get("/health")
async def health(request: Request) -> dict:
    """Liveness, plus where the model came from: registry, fallback or none (N4)."""
    model = getattr(request.app.state, "model", None)
    return {"status": "ok", "model_source": model.source if model else "none"}


@app.get("/v1/model")
async def get_deployed_model(request: Request) -> dict:
    """F5: name, version, alias and type of the loaded unusual-condition model."""
    model = getattr(request.app.state, "model", None)
    if model is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "unavailable", "message": "No unusual-condition model is loaded."},
        )
    return model.info()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "validation_service_c1.receive_chunks:app",
        host="127.0.0.1",
        port=3333,
    )
