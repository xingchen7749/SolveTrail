from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe

from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.cache import get_conditional_response
from django.utils.http import quote_etag
from django.views.decorators.cache import cache_control, never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe
from django.views.decorators.vary import vary_on_cookie

from training.forms import AvatarForm, CurrentPasswordForm, UsernameChangeForm
from training.models import ProfileChangeVerification, UserAvatar
from training.services.analytics import render_training_page


def avatar_context(request):
    return {"has_avatar": request.user.is_authenticated and UserAvatar.objects.filter(user=request.user).exists()}


@login_required
@sensitive_post_parameters("old_password", "new_password1", "new_password2")
@never_cache
@require_http_methods(["GET", "POST"])
def profile(request):
    action = request.POST.get("action") if request.method == "POST" else None
    if action in ("username", "password"):
        return redirect(f"profile-{action}")
    if request.method == "POST":
        if action == "avatar":
            return change_avatar(request)
        return HttpResponseBadRequest("未知的个人账号操作。")
    return render_training_page(request, "training/profile.html", {})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def change_avatar(request):
    form = AvatarForm(request.POST, request.FILES) if request.method == "POST" else AvatarForm()
    if form.is_bound and form.is_valid():
        UserAvatar.objects.update_or_create(user=request.user, defaults={"image": form.cleaned_data["avatar"]})
        messages.success(request, "头像已更新。")
        return redirect("profile")
    return render_training_page(request, "training/avatar_change.html", {"avatar_form": form})


def change_form(action, user, data=None):
    if action == "username":
        return UsernameChangeForm(data, instance=user)
    return SetPasswordForm(user, data)


@transaction.atomic
def save_verified_change(request, action, token):
    verification = ProfileChangeVerification.objects.select_for_update().filter(
        session_id=request.session.session_key, user=request.user, action=action, token=token,
    ).first()
    if verification is None or verification.expires_at <= timezone.now():
        return None
    user = get_user_model().objects.select_for_update().get(pk=request.user.pk)
    if user.password != request.user.password:
        return None
    form = change_form(action, user, request.POST)
    if not form.is_valid():
        return form
    if action == "username":
        try:
            with transaction.atomic():
                user.save(update_fields=["username"])
        except IntegrityError:
            form.validate_unique()
            if not form.has_error("username", "unique"):
                raise
            return form
    else:
        form.save(commit=False)
        user.save(update_fields=["password"])
    verification.delete()
    if action == "password":
        update_session_auth_hash(request, user)
    return form


@login_required
@sensitive_post_parameters("old_password", "new_password1", "new_password2", "verification")
@never_cache
@require_http_methods(["GET", "POST"])
def change_profile(request, action):
    step = request.POST.get("step") if request.method == "POST" else None
    form = CurrentPasswordForm(request.user, request.POST if step == "verify" else None)
    token = ""
    if step == "verify" and form.is_valid():
        token = token_urlsafe(32)
        ProfileChangeVerification.objects.update_or_create(
            session_id=request.session.session_key,
            defaults={"user": request.user, "action": action, "token": token,
                      "expires_at": timezone.now() + timedelta(minutes=5)},
        )
        form = change_form(action, request.user)
    elif step == "save":
        token = request.POST.get("verification", "")
        result = save_verified_change(request, action, token)
        if result is None:
            token = ""
            messages.error(request, "请重新验证当前密码。")
        elif result.errors:
            form = result
        else:
            message = "用户名已更新，下次请使用新用户名登录。" if action == "username" else "密码已更新。"
            messages.success(request, message)
            return redirect("profile")
    return render_training_page(request, "training/profile_change.html", {
        "form": form, "verification": token, "action": action,
        "title": "修改用户名" if action == "username" else "修改密码",
    })


@login_required
@require_safe
@cache_control(private=True, no_cache=True)
@vary_on_cookie
def avatar(request):
    data = UserAvatar.objects.filter(user=request.user).values_list("image", flat=True).first()
    if data is None:
        raise Http404
    etag = quote_etag(sha256(data).hexdigest())
    response = HttpResponse(data, content_type="image/png", headers={"ETag": etag})
    return get_conditional_response(request, etag=etag, response=response)
