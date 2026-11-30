import logging

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import service
from .schema import SensorBatch
from .service import ChunkProcessingError

logger = logging.getLogger("uvicorn.error")

app = FastAPI(title="F1 - Chunk Validation Service")


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    """FAILURE 1 (422): the chunk does not match the schema, so M2 is never called.

    Turns FastAPI's raw error list into one readable line per problem, e.g.
    "record 1, field 'operating_mode': Input should be 'HIGH_LOAD', 'NORMAL', ..."
    """
    problems = []
    for err in exc.errors():
        loc = err["loc"]
        record_index = (
            loc[2]
            if len(loc) >= 3
            and loc[:2] == ("body", "records")
            and isinstance(loc[2], int)
            else None
        )
        field = loc[-1] if loc and isinstance(loc[-1], str) else "body"
        where = (
            f"record {record_index}, field '{field}'"
            if record_index is not None
            else f"'{field}'"
        )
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
            "message": f"Chunk rejected: {len(problems)} validation error(s). "
            "Nothing was passed to M2.",
            "errors": problems,
        },
    )


@app.post("/v1/chunks")
def receive_chunk(batch: SensorBatch) -> dict:
    """F1: accept a chunk, validate it, pass it to M2 to impute missing values.

    1. FastAPI validates the body against SensorBatch (failure -> 422 above).
    2. The valid chunk goes to M2 (failure -> 500 below).
    3. On success, returns a summary plus the imputed records.
    """
    try:
        result = service.process_chunk(batch)
    except ChunkProcessingError as exc:
        # FAILURE 2 (500): the data was valid, but processing it crashed.
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=exc.detail,
        ) from exc
    return result.response


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "validation_service_c1.receive_chunks:app",
        host="127.0.0.1",
        port=3333,
    )
