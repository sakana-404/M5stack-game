"""HTTP/HTTPS JSON sender for Site SOS edge events."""

from typing import Any, Dict, Optional

import requests

from config import BASE_URL, DEVICE_ID, VERIFICATION_KEY, VERIFY_TLS


class EdgeSender:
    """Send detected events to the backend REST APIs."""

    EVENT_PATHS = {
        "environment": "/api/edge/environment",
        "human": "/api/edge/human",
        "fall": "/api/edge/fall",
    }

    def __init__(
        self,
        base_url: str = BASE_URL,
        device_id: str = DEVICE_ID,
        verification_key: str = VERIFICATION_KEY,
        verify_tls: bool = VERIFY_TLS,
        timeout: float = 5.0,
    ) -> None:
        """Initialize an edge sender.

        Args:
            base_url: Backend base URL, for example http://192.168.1.10:5000.
            device_id: Registered camera/sensor ID.
            verification_key: Exactly 16-character camera key.
            verify_tls: Whether HTTPS certificate verification is enabled.
            timeout: HTTP request timeout in seconds.

        Returns:
            None.

        Raises:
            ValueError: When verification_key is not 16 characters.
        """
        if len(verification_key) != 16:
            raise ValueError("verification_key must contain exactly 16 characters")
        self.base_url = base_url.rstrip("/")
        self.device_id = device_id
        self.verification_key = verification_key
        self.verify_tls = verify_tls
        self.timeout = timeout

    def _send(
        self, event_name: str, details: Optional[str] = None
    ) -> Dict[str, Any]:
        """Send one event type to the backend.

        Args:
            event_name: One of environment, human, or fall.
            details: Optional detection details.

        Returns:
            Server JSON response dictionary.

        Raises:
            ValueError: When event_name is invalid or details is too long.
            requests.RequestException: When network transport fails.
            RuntimeError: When the server returns an unsuccessful response.
        """
        if event_name not in self.EVENT_PATHS:
            raise ValueError("Unsupported edge event name")
        if details is not None:
            details = str(details).strip()
            if len(details) > 2000:
                raise ValueError("details must not exceed 2000 characters")

        payload: Dict[str, Any] = {}
        if details:
            payload["details"] = details

        response = requests.post(
            self.base_url + self.EVENT_PATHS[event_name],
            json=payload,
            headers={
                "X-Camera-ID": self.device_id,
                "X-Verification-Key": self.verification_key,
                "Content-Type": "application/json",
            },
            timeout=self.timeout,
            verify=self.verify_tls,
        )

        try:
            body = response.json()
        except requests.exceptions.JSONDecodeError:
            body = {"success": False, "error": response.text[:500]}

        if not response.ok:
            raise RuntimeError(
                f"Backend returned HTTP {response.status_code}: "
                f"{body.get('error', 'Unknown error')}"
            )
        return body

    def send_environment(self, details: Optional[str] = None) -> Dict[str, Any]:
        """Send an environment-anomaly event.

        Args:
            details: Optional detection information.

        Returns:
            Server JSON response.
        """
        return self._send("environment", details)

    def send_human(self, details: Optional[str] = None) -> Dict[str, Any]:
        """Send a person-anomaly event.

        Args:
            details: Optional detection information.

        Returns:
            Server JSON response.
        """
        return self._send("human", details)

    def send_fall(self, details: Optional[str] = None) -> Dict[str, Any]:
        """Send a person-fall event.

        Args:
            details: Optional detection information.

        Returns:
            Server JSON response.
        """
        return self._send("fall", details)

    def check_health(self) -> Dict[str, Any]:
        """Check that the backend is reachable.

        Args:
            None.

        Returns:
            Backend health JSON.

        Raises:
            requests.RequestException: When network transport fails.
        """
        response = requests.get(
            self.base_url + "/api/health",
            timeout=self.timeout,
            verify=self.verify_tls,
        )
        response.raise_for_status()
        return response.json()