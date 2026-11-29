"""HTTP application shell; scenario and plan operations are added in stage 5."""

from fastapi import FastAPI


app = FastAPI(title="Supplier", version="0.1.0", description="Application shell; business endpoints are not implemented yet.")
