from django import forms
from django.contrib.auth.forms import BaseUserCreationForm

from .credentials import numeric_uid
from .models import Platform
from .platforms import InputError, normalize_handle

class RegisterForm(BaseUserCreationForm):
    class Meta(BaseUserCreationForm.Meta):
        error_messages = {"username": {"unique": "该用户名已被使用"}}


class AccountForm(forms.Form):
    platform = forms.ChoiceField(label="平台", choices=Platform.choices)
    handle = forms.CharField(
        label="平台账号", max_length=100, widget=forms.TextInput(attrs={"placeholder": "输入 OJ 用户名"}),
    )

    def clean(self):
        data = super().clean()
        if data.get("platform") and data.get("handle"):
            try:
                data["handle"], _ = normalize_handle(data["platform"], data["handle"])
                if data["platform"] in {Platform.LUOGU, Platform.NOWCODER}:
                    numeric_uid(data["handle"])
            except InputError as error:
                self.add_error("handle", str(error))
        return data
