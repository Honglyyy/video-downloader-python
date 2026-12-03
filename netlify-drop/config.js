/**
 * MediaDrop Frontend Configuration (Netlify Drop Ready)
 *
 * Leave API_BASE_URL as "" (empty string) when:
 *   1. Running locally via `./run.sh` or `python3 -m backend.server` (same-origin), OR
 *   2. Using Netlify `_redirects` proxy rules to forward `/api/*` to your backend, OR
 *   3. Configuring the backend URL right inside the web UI ("Backend Settings" button).
 *
 * Or set API_BASE_URL directly before dragging `netlify-drop/` onto https://app.netlify.com/drop:
 *   API_BASE_URL: "https://your-mediadrop-backend.onrender.com"
 */
window.MEDIADROP_CONFIG = {
  API_BASE_URL: "",
};
