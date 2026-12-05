from pathlib import Path

import pytest

from axiom.config import ConfigError, load_settings
from axiom.personality import PersonalityProfile, personality_prompt


def _config(tmp_path: Path, personality: str = "") -> Path:
    config = tmp_path / "config.toml"
    config.write_text(
        '[models.flash]\nlabel = "Fixture"\nmodel = "deepseek/fixture"\n' + personality,
        encoding="utf-8",
    )
    return config


def test_baseline_is_default_and_optional_name_is_configurable(tmp_path: Path):
    default = load_settings(_config(tmp_path), environ={}).personality
    assert default == PersonalityProfile()
    profile = load_settings(
        _config(tmp_path, '[personality]\naddress_name = "Ana María"\nadaptive = false\n'),
        environ={},
    ).personality
    prompt = personality_prompt(profile, "Debug the build ASAP, lol.")
    assert "Lead with the answer" in prompt
    assert '"Ana María" sparingly' in prompt
    assert prompt == personality_prompt(profile, "")
    assert personality_prompt(PersonalityProfile(enabled=False), "Debug ASAP") == ""


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        ('enabled = "true"', "personality.enabled"),
        ("adaptive = 1", "personality.adaptive"),
        ('address_name = ""', "personality.address_name"),
        ('address_name = "two\\nlines"', "personality.address_name"),
        ('tone = "unknown"', "Unknown personality settings"),
    ],
)
def test_personality_configuration_validates_supported_values(tmp_path: Path, raw: str, error: str):
    with pytest.raises(ConfigError, match=error):
        load_settings(_config(tmp_path, f"[personality]\n{raw}\n"), environ={})


def test_style_cues_keep_precision_and_urgency_ahead_of_banter():
    profile = PersonalityProfile()
    technical = personality_prompt(profile, "Help debug the failing build.")
    assert "language-tagged code blocks" in technical
    urgent = personality_prompt(profile, "Debug this ASAP, lol.")
    assert "language-tagged code blocks" in urgent
    assert "Under urgency" in urgent
    assert "Match light banter" not in urgent
    assert "Match light banter" in personality_prompt(profile, "Haha, that's a good one.")


@pytest.mark.parametrize(
    "text",
    [
        "Download the ABC export now!!",
        "Please summarize the class schedule.",
        'Summarize the phrase "urgent debugging, lol".',
        "Summarize `compiler error ASAP`.",
        "Summarize this example.\n```python\n# Debug urgently, haha\n```",
        "Summarize this quotation.\n> Debug it ASAP, lol",
    ],
)
def test_pasted_content_and_punctuation_alone_do_not_pick_a_tone(text: str):
    profile = PersonalityProfile()
    baseline = personality_prompt(profile, "")
    assert personality_prompt(profile, text) == baseline
