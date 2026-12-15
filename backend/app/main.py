from fastapi import FastAPI

app = FastAPI(
    title="NexusPilot AX",
    description="Evidence-grounded, reliable agentic automation.",
    version="0.1.0",
)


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
