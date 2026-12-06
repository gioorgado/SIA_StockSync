"""The single place where one app calls another over HTTP.
Tests replace `send` so calls go to in-process TestClients instead of the network."""
import httpx


def send(method: str, url: str, body=None, headers=None, params=None) -> tuple[int, object]:
    """Return (status_code, json_or_text). Raises httpx errors if the target can't be reached."""
    # 5 seconds per call; give up connecting after 1 second so a stopped service fails fast
    response = httpx.request(method, url, json=body, headers=headers or {}, params=params,
                             timeout=httpx.Timeout(5.0, connect=1.0))
    try:
        data = response.json()
    except ValueError:
        data = response.text
    return response.status_code, data
