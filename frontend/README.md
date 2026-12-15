# GeM OEM Verification — frontend

TypeScript + Vite port of `backend/app/static/ui.html` (same UI and behaviour, split into modules).

    npm install
    npm run dev        # http://localhost:5173; calls the backend at VITE_API_BASE (frontend/.env, default http://127.0.0.1:8000)
    npm run build      # typecheck + production bundle in dist/

Start the backend first (`python -m backend.app`). To use a backend elsewhere, set `VITE_API_BASE`
(that backend's `ALLOWED_ORIGINS` must include the UI origin).

| File | Purpose |
|------|---------|
| `index.html` | Page markup |
| `src/styles.css` | Styles (unchanged from ui.html) |
| `src/main.ts` | State, rendering, SSE event handling, form flow |
| `src/landBorder.ts`, `mapData.ts`, `cities.ts` | Land-border SVG map panel |
| `src/api.ts`, `types.ts`, `constants.ts`, `util.ts` | API client, types, constants, helpers |
