import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.views.decorators.http import require_http_methods

from ..analytics import render_training_page
from ..models import AppearancePreference


MODES = {"system": "跟随系统", "light": "浅色", "dark": "深色"}
PRESETS = {"solvetrail": "SolveTrail 默认", "chatgpt": "ChatGPT 风格"}
LABELS = {"accent": "强调色", "paper": "背景色", "ink": "文字色", "heatmap": "热力图主色"}
PALETTES = {
    "solvetrail": {
        "light": {"accent": "#235343", "paper": "#ffffff", "ink": "#222222", "heatmap": "#235343"},
        "dark": {"accent": "#91d6b5", "paper": "#191d1b", "ink": "#e7eee9", "heatmap": "#9cda98"},
    },
    "chatgpt": {
        "light": {"accent": "#3866ef", "paper": "#ffffff", "ink": "#1a1c1f", "heatmap": "#235343"},
        "dark": {"accent": "#81a8ff", "paper": "#212121", "ink": "#ececec", "heatmap": "#9cda98"},
    },
}
HEX = re.compile(r"#[0-9a-fA-F]{6}")


def preference(user):
    return getattr(user, "appearance", None) or AppearancePreference()


def theme_context(request):
    pref = preference(request.user)
    palette = PALETTES.get(pref.preset, PALETTES["solvetrail"])
    tokens = {}
    for scheme, defaults in palette.items():
        for name, default in defaults.items():
            key = f"{scheme}_{name}"
            value = pref.colors.get(key, "")
            if name == "heatmap" and not HEX.fullmatch(value):
                continue
            tokens[key.replace("_", "-")] = value if HEX.fullmatch(value) else default
    return {"appearance_mode": pref.mode, "appearance_tokens": tokens}


@login_required
@require_http_methods(["GET", "POST"])
def appearance(request):
    pref = preference(request.user)
    mode, preset, colors = pref.mode, pref.preset, pref.colors
    error = ""
    if request.method == "POST":
        mode = request.POST.get("mode")
        preset = request.POST.get("preset")
        colors = {}
        for scheme in ("light", "dark"):
            for name in LABELS:
                key = f"{scheme}_{name}"
                value = request.POST.get(key, "").strip()
                if value:
                    colors[key] = value
        if mode not in MODES or preset not in PRESETS:
            error = "请选择有效的颜色模式和主题。"
        elif any(not HEX.fullmatch(value) for value in colors.values()):
            error = "颜色请输入 # 和六位十六进制数字，例如 #3866EF。"
        else:
            AppearancePreference.objects.update_or_create(
                user=request.user, defaults={"mode": mode, "preset": preset, "colors": colors},
            )
            messages.success(request, "外观设置已保存。")
            return redirect("appearance")
    groups = []
    for scheme in ("light", "dark"):
        fields = [(key, label, colors.get(f"{scheme}_{key}", ""),
                   PALETTES.get(preset, PALETTES["solvetrail"])[scheme][key])
                  for key, label in LABELS.items()]
        groups.append((scheme, MODES[scheme], fields))
    return render_training_page(request, "training/appearance.html", {
        "mode": mode, "preset": preset, "modes": MODES, "presets": PRESETS,
        "groups": groups, "palettes": PALETTES, "error": error,
    })
