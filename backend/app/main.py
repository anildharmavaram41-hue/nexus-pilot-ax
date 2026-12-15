from fastapi import FastAPI

from backend.app.api.documents import router as documents_router


app = FastAPI(
    title="NexusPilot AX",
    description="Evidence-grounded, reliable agentic automation.",
    version="0.1.0",
)


app.include_router(documents_router)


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
