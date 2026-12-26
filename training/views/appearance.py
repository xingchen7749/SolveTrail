import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.views.decorators.http import require_http_methods

from training.models import AppearancePreference
from training.services.analytics import render_training_page


MODES = {"system": "跟随系统", "light": "浅色", "dark": "深色"}
LABELS = {"accent": "强调色", "paper": "背景色", "ink": "文字色", "heatmap": "热力图主色"}
DEFAULT_COLORS = {
    "light": {"accent": "#3866ef", "paper": "#ffffff", "ink": "#1a1c1f", "heatmap": "#235343"},
    "dark": {"accent": "#81a8ff", "paper": "#212121", "ink": "#ececec", "heatmap": "#9cda98"},
}
HEX = re.compile(r"#[0-9a-fA-F]{6}")


def preference(user):
    return getattr(user, "appearance", None) or AppearancePreference()


def theme_context(request):
    pref = preference(request.user)
    tokens = {}
    for scheme, defaults in DEFAULT_COLORS.items():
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
    mode, colors = pref.mode, pref.colors
    error = ""
    if request.method == "POST":
        mode = request.POST.get("mode")
        colors = {}
        for scheme in ("light", "dark"):
            for name in LABELS:
                key = f"{scheme}_{name}"
                value = request.POST.get(key, "").strip()
                if value:
                    colors[key] = value
        if mode not in MODES:
            error = "请选择有效的颜色模式。"
        elif any(not HEX.fullmatch(value) for value in colors.values()):
            error = "颜色请输入 # 和六位十六进制数字，例如 #3866EF。"
        else:
            AppearancePreference.objects.update_or_create(
                user=request.user, defaults={"mode": mode, "colors": colors},
            )
            messages.success(request, "外观设置已保存。")
            return redirect("appearance")
    groups = []
    for scheme in ("light", "dark"):
        fields = [(key, label, colors.get(f"{scheme}_{key}", ""),
                   DEFAULT_COLORS[scheme][key])
                  for key, label in LABELS.items()]
        groups.append((scheme, MODES[scheme], fields))
    return render_training_page(request, "training/appearance.html", {
        "mode": mode, "modes": MODES,
        "groups": groups, "error": error,
    })
