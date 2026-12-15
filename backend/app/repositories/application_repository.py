from __future__ import annotations

from datetime import datetime, timezone

from ..schemas.application import ApplicationCreate, ApplicationRecord
from ..services.storage_service import Storage
from ..utils.identifiers import new_id


class ApplicationRepository:
    def __init__(self, storage: Storage):
        self.s = storage

    def _path(self, app_id: str):
        return self.s.app_dir(app_id) / "application.json"

    def create(self, body: ApplicationCreate) -> ApplicationRecord:
        app_id = new_id()
        self.s.app_dir(app_id, create=True)
        rec = ApplicationRecord(application_id=app_id, created_at=datetime.now(timezone.utc).isoformat(), form=body.form,
                                demo_case_id=body.demo_case_id)
        self.s.write_json(self._path(app_id), rec.model_dump())
        return rec

    def get(self, app_id: str) -> ApplicationRecord:
        return ApplicationRecord(**self.s.read_json(self._path(app_id)))

    def save(self, rec: ApplicationRecord) -> None:
        self.s.write_json(self._path(rec.application_id), rec.model_dump())  # schema-validated by the model

    def list(self) -> list[dict]:
        out = []
        for app_id in self.s.list_application_ids():
            try:
                r = self.get(app_id)
                out.append({"application_id": r.application_id, "name": r.form.applicant.name, "role": r.form.applicant.role,
                            "status": r.status, "created_at": r.created_at, "latest_run_id": r.latest_run_id, "demo_case_id": r.demo_case_id})
            except Exception:  # noqa: BLE001 - one corrupt application must not break the listing
                out.append({"application_id": app_id, "status": "CORRUPT"})
        return sorted(out, key=lambda x: x.get("created_at", ""), reverse=True)
