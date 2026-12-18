from fastapi import FastAPI

from backend.app.api.documents import (
    router as documents_router,
)
from backend.app.api.pdf_documents import (
    router as pdf_router,
)
from backend.app.api.url_documents import (
    router as url_router,
)
from backend.app.api.extractions import (
    router as extractions_router,
)
from backend.app.api.actions import (
    router as actions_router,
)
from backend.app.api.executions import (
    router as executions_router,
)
from backend.app.api.chat import (
    router as chat_router,
)
from backend.app.api.instructions import (
    router as instructions_router,
)
from backend.app.api.refinements import (
    router as refinements_router,
)


app = FastAPI(
    title="NexusPilot AX",
    description=(
        "Evidence-grounded, "
        "reliable agentic automation."
    ),
    version="0.1.0",
)


app.include_router(url_router)
app.include_router(documents_router)
app.include_router(pdf_router)
app.include_router(extractions_router)
app.include_router(actions_router)
app.include_router(executions_router)
app.include_router(chat_router)
app.include_router(instructions_router)
app.include_router(refinements_router)


@app.get("/")
def root():

    return {
        "application": "NexusPilot AX",
        "version": app.version,
        "description": app.description,
    }


@app.get("/health")
def health_check():

    return {"status": "ok"}
