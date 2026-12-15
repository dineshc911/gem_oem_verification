from __future__ import annotations

from fastapi import APIRouter, Depends, File, UploadFile

from ..dependencies import Container, container
from ..schemas.application import ApplicationCreate
from ..services import document_extractor

router = APIRouter(prefix="/api/v1/applications", tags=["applications"])


@router.post("", status_code=201)
def create_application(body: ApplicationCreate, c: Container = Depends(container)):
    rec = c.apps.create(body)  # Pydantic validates and normalises the form before anything is stored
    c.audit.log(rec.application_id, "application.created", "applicant", name=rec.form.applicant.name)
    return rec


@router.get("")
def list_applications(c: Container = Depends(container)):
    return {"items": c.apps.list()}


@router.get("/{application_id}")
def get_application(application_id: str, c: Container = Depends(container)):
    return c.apps.get(application_id)


@router.post("/{application_id}/documents", status_code=201)
async def upload_documents(application_id: str, files: list[UploadFile] = File(...), c: Container = Depends(container)):
    rec = c.apps.get(application_id)
    saved = []
    for f in files:
        data = await f.read(document_extractor.MAX_BYTES + 1)
        saved.append(document_extractor.save_document(c.storage.app_dir(application_id), f.filename or "upload", data))
    rec.documents.extend(saved)
    c.apps.save(rec)
    c.audit.log(application_id, "documents.uploaded", "applicant", count=len(saved))
    return {"documents": saved}
