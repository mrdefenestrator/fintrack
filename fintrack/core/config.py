"""Locations of repo-level config files, resolved relative to the package.

Centralized so the CLI and web apps work from any working directory.
"""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIGS_DIR = PROJECT_ROOT / "configs"

CATEGORIES_CONFIG = CONFIGS_DIR / "categories.yaml"
NORMALIZATION_CONFIG = CONFIGS_DIR / "normalization.yaml"
ALERTS_CONFIG = CONFIGS_DIR / "alerts.yaml"
INSIGHTS_CONFIG = CONFIGS_DIR / "insights.yaml"
INSTITUTIONS_DIR = CONFIGS_DIR / "institutions"
INSTITUTION_ALIASES_CONFIG = CONFIGS_DIR / "institution_aliases.yaml"
