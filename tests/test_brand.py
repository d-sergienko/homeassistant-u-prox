"""Brand images shipped with the integration."""

from __future__ import annotations

from http import HTTPStatus
from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from PIL import Image
import pytest
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

BRAND = Path(__file__).parent.parent / "custom_components" / "u_prox" / "brand"


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("icon.png", (256, 256)),
        ("icon@2x.png", (512, 512)),
        ("logo.png", (512, 128)),
        ("logo@2x.png", (1024, 256)),
        ("dark_logo.png", (512, 128)),
        ("dark_logo@2x.png", (1024, 256)),
    ],
)
def test_brand_image_sizes(name: str, size: tuple[int, int]) -> None:
    """Sizes follow the Home Assistant brands rules; edges are trimmed."""
    with Image.open(BRAND / name) as image:
        assert image.format == "PNG"
        assert image.mode == "RGBA"
        assert image.size == size
        assert image.getchannel("A").getbbox() == (0, 0, *size)


@pytest.mark.parametrize(
    ("requested", "served"),
    [
        ("icon.png", "icon.png"),
        ("logo@2x.png", "logo@2x.png"),
        ("dark_logo.png", "dark_logo.png"),
        ("dark_icon.png", "icon.png"),  # fallback
    ],
)
async def test_brand_images_served_locally(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, requested: str, served: str
) -> None:
    """Home Assistant serves the images from the integration, not from the CDN."""
    assert await async_setup_component(hass, "brands", {})
    client = await hass_client()
    response = await client.get(f"/api/brands/integration/u_prox/{requested}")
    assert response.status == HTTPStatus.OK
    assert await response.read() == (BRAND / served).read_bytes()
