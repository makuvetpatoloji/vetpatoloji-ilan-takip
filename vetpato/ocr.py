"""Tesseract OCR sarmalayıcısı.

memurlar.net ilan tablolarını resim olarak yayımlıyor; bazı üniversiteler de
taranmış PDF koyuyor. Bunlar OCR ile okunur. GitHub Actions'ta tesseract
yoksa ilk ihtiyaç anında otomatik kurulur (yalnızca o çalıştırmada ~30 sn).
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from io import BytesIO

log = logging.getLogger(__name__)


class Ocr:
    def __init__(self, enabled: bool = True, auto_install: bool = True, langs: str = "tur+eng"):
        self.enabled = enabled
        self.auto_install = auto_install
        self.langs = langs
        self._ready: bool | None = None
        self.images_done = 0

    def available(self) -> bool:
        if not self.enabled:
            return False
        if self._ready is None:
            self._ready = self._check()
            if not self._ready and self.auto_install and self._install():
                self._ready = self._check()
            if not self._ready:
                log.warning("OCR kullanılamıyor (tesseract bulunamadı); resim içerikli ilanlar okunamayacak.")
        return bool(self._ready)

    def _check(self) -> bool:
        exe = shutil.which("tesseract")
        if not exe:
            return False
        try:
            proc = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=30)
        except Exception:  # noqa: BLE001
            return False
        langs = set((proc.stdout + proc.stderr).split())
        if "tur" not in langs:
            log.warning("tesseract Türkçe dil paketi (tur) yok; İngilizce ile okunacak.")
            self.langs = "eng"
        return True

    def _install(self) -> bool:
        if os.environ.get("GITHUB_ACTIONS") != "true" or not shutil.which("sudo"):
            return False
        log.info("OCR için tesseract kuruluyor (yalnızca bu çalıştırmada)...")
        try:
            subprocess.run(["sudo", "apt-get", "update", "-qq"], check=True, timeout=300, capture_output=True)
            subprocess.run(
                ["sudo", "apt-get", "install", "-y", "-qq", "tesseract-ocr", "tesseract-ocr-tur"],
                check=True,
                timeout=600,
                capture_output=True,
            )
            return True
        except Exception as e:  # noqa: BLE001
            log.error("tesseract kurulamadı: %s", e)
            return False

    def image_to_text(self, image) -> str:
        """PIL.Image ya da resim baytlarını metne çevirir."""
        from PIL import Image

        if isinstance(image, (bytes, bytearray)):
            image = Image.open(BytesIO(image))
        img = image.convert("L")
        if img.width < 1800:
            factor = min(3.0, 1800 / max(1, img.width))
            img = img.resize((int(img.width * factor), int(img.height * factor)), Image.LANCZOS)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "sayfa.png")
            img.save(path)
            env = dict(os.environ, OMP_THREAD_LIMIT="1")  # paralel çalıştırmada çekirdekleri paylaş
            proc = subprocess.run(
                ["tesseract", path, "stdout", "-l", self.langs, "--psm", "6"],
                capture_output=True,
                timeout=240,
                env=env,
            )
        self.images_done += 1
        return proc.stdout.decode("utf-8", "replace")

    def many(self, images: list, workers: int = 4) -> list[str]:
        """Birden çok resmi paralel okur (tesseract ayrı süreçlerde çalışır)."""
        from concurrent.futures import ThreadPoolExecutor

        if not images:
            return []

        def one(img):
            try:
                return self.image_to_text(img)
            except Exception as e:  # noqa: BLE001
                log.warning("OCR hatası: %s", e)
                return ""

        with ThreadPoolExecutor(max_workers=workers) as ex:
            return list(ex.map(one, images))
