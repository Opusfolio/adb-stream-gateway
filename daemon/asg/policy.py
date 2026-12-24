"""Trusted, in-process policies. No code or module names are loaded from JSON."""

from pathlib import Path
from typing import Protocol


class Policy(Protocol):
    def native(self, bgr) -> bool: ...


class Disabled:
    def native(self, bgr):
        return False


class Anchors:
    def __init__(self, cfg, root):
        import cv2

        self.width, self.height = cfg["reference_size"]
        if not (0 < self.width <= 16384 and 0 < self.height <= 16384 and cfg["rules"]):
            raise ValueError("invalid reference")
        self.rules = []
        root = Path(root).resolve()
        for rule in cfg["rules"]:
            x, y, w, h = rule["roi"]
            score = rule.get("threshold", 0.9)
            if not (
                0 <= x < x + w <= self.width
                and 0 <= y < y + h <= self.height
                and 0 <= score <= 1
                and rule.get("action", "native") == "native"
            ):
                raise ValueError("invalid anchor")
            path = (root / rule["template"]).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("invalid template")
            pattern = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if pattern is None or pattern.shape[0] > h or pattern.shape[1] > w:
                raise ValueError("template must fit ROI")
            self.rules.append(((x, y, w, h), pattern, score))

    def native(self, bgr):
        import cv2

        sy, sx = bgr.shape[0] / self.height, bgr.shape[1] / self.width
        if abs(sx / sy - 1) > 0.02:
            return True  # wrong orientation: anchor cannot rule out a sensitive screen
        for (x, y, w, h), pattern, threshold in self.rules:
            crop = bgr[
                round(y * sy) : round((y + h) * sy), round(x * sx) : round((x + w) * sx)
            ]
            if not crop.size:
                return True
            if crop.shape[:2] != (h, w):
                crop = cv2.resize(crop, (w, h), interpolation=cv2.INTER_AREA)
            # Normalized squared difference also works on flat-colour icons.
            error = cv2.minMaxLoc(cv2.matchTemplate(crop, pattern, cv2.TM_SQDIFF))[0]
            if 1 - (max(0, error) / pattern.size) ** 0.5 / 255 >= threshold:
                return True
        return False


REGISTRY = {"template": Anchors, "roi_anchor": Anchors}


def build(device) -> Policy:
    cfg = device["policy"]
    if cfg["enabled"] is False:
        return Disabled()
    return REGISTRY[cfg["type"]](cfg, device["policy_root"])
