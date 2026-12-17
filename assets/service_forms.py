import uuid

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import AssetAttachment
from .service_models import ServicePlan, ServiceCompletion
from .service_logic import eligible_recipient, month_end, shifted


class ServicePlanForm(forms.ModelForm):
    class Meta:
        model = ServicePlan
        fields = ['title', 'kind', 'requirement', 'coordinator', 'first_due', 'month_precision', 'unit', 'interval', 'basis', 'protocol_required', 'email_enabled', 'reminder_days']
        widgets = {'first_due': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'), 'requirement': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, asset, **kwargs):
        super().__init__(*args, **kwargs)
        self.asset = asset
        people = get_user_model().objects.filter(is_active=True).select_related('profile').order_by('username')
        self.fields['coordinator'].queryset = people.filter(pk__in=[u.pk for u in people if eligible_recipient(u, asset)])
        self.fields['coordinator'].initial = asset.responsible_person_id
        if 'first_due' in self.fields:
            self.fields['first_due'].input_formats = ['%Y-%m-%d']
        self.fields['reminder_days'].help_text = 'Liczby oddzielone przecinkami, np. 30,14,7,1,0. Zaległości: co 7 dni oraz do przełożonych.'
        if 'month_precision' in self.fields:
            self.fields['month_precision'].help_text = 'Wybierz dowolny dzień miesiąca z dokumentu. System zachowa miesiąc i rok, a zaległość policzy po końcu miesiąca.'
        self.fields['email_enabled'].help_text = 'Codzienny zbiorczy e-mail do koordynatora; po terminie również do administratorów i zarządzających z dostępem do modułu.'
        if 'basis' in self.fields:
            self.fields['basis'].help_text = 'Stały harmonogram zachowuje terminy mimo spóźnienia. Cykl od wykonania biegnie od pozytywnego zamknięcia.'

    def clean_reminder_days(self):
        value = self.cleaned_data['reminder_days']
        try:
            days = {int(v.strip()) for v in value.split(',')}
            if not days or len(days) > 20 or any(d < 0 or d > 3650 for d in days):
                raise ValueError
        except ValueError:
            raise ValidationError('Podaj od 1 do 20 liczb dni w zakresie 0–3650.')
        return ','.join(map(str, sorted(days, reverse=True)))

    def clean(self):
        data = super().clean()
        if not self.asset.is_active or self.asset.status != 'active':
            raise ValidationError('Plany można tworzyć dla aktywnych urządzeń.')
        if data.get('kind') == 'formal' and not data.get('requirement'):
            self.add_error('requirement', 'Podaj podstawę obowiązku i źródło terminu.')
        if data.get('first_due'):
            if data.get('month_precision'):
                data['first_due'] = month_end(data['first_due'])
            if data.get('unit') != 'once' and data.get('interval'):
                try:
                    shifted(data['first_due'], data['unit'], data['interval'])
                except (ValueError, OverflowError):
                    self.add_error('interval', 'Cykl wykracza poza obsługiwany zakres dat.')
        return data


class ServiceVisitForm(forms.Form):
    visit_date = forms.DateField(label='Planowana wizyta', required=False, widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'))
    status = forms.ChoiceField(label='Etap', choices=[('open', 'Do wykonania'), ('scheduled', 'Zaplanowany'), ('in_progress', 'W realizacji')])
    executor = forms.CharField(label='Wykonawca', max_length=255, required=False)
    notes = forms.CharField(label='Uzasadnienie / uwagi', max_length=5000, widget=forms.Textarea(attrs={'rows': 3}))


class ServiceCompletionForm(forms.ModelForm):
    request_id = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)

    class Meta:
        model = ServiceCompletion
        fields = ['performed_on', 'executor', 'result', 'notes', 'protocol', 'next_due', 'request_id']
        widgets = {'performed_on': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'), 'next_due': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'), 'notes': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, occurrence, **kwargs):
        super().__init__(*args, **kwargs)
        self.occurrence = occurrence
        self.fields['protocol'].queryset = AssetAttachment.objects.filter(asset_id=occurrence.plan.asset_id)
        self.fields['performed_on'].initial = timezone.localdate()
        self.fields['next_due'].help_text = 'Dla cyklu od wykonania lub planu jednorazowego. Stałego harmonogramu nie przesuwamy automatycznie.'

    def clean(self):
        data = super().clean()
        if data.get('performed_on') and data['performed_on'] > timezone.localdate():
            self.add_error('performed_on', 'Data rzeczywistego wykonania nie może być przyszła.')
        if data.get('result') == 'positive' and self.occurrence.plan.protocol_required and not data.get('protocol'):
            self.add_error('protocol', 'Wybierz wymagany protokół. Dodaj go wcześniej w załącznikach kartoteki.')
        if data.get('next_due'):
            if data.get('performed_on') and data['next_due'] <= data['performed_on']:
                self.add_error('next_due', 'Następny termin musi być po wykonaniu.')
            if data.get('result') != 'positive':
                self.add_error('next_due', 'Wynik negatywny lub warunkowy nie wyznacza kolejnego terminu.')
            if self.occurrence.plan.basis == 'fixed' and self.occurrence.plan.unit != 'once':
                self.add_error('next_due', 'Stały harmonogram zachowuje terminy. Nowy termin formalny wymaga osobnego planu i wyjaśnienia starego obowiązku.')
        return data

    def validate_unique(self):
        # UUID retries are compared against the immutable record in domain logic.
        self.instance.validate_unique(exclude=['request_id', 'occurrence'])


class ServiceReasonForm(forms.Form):
    reason = forms.CharField(label='Uzasadnienie', max_length=5000, widget=forms.Textarea(attrs={'rows': 3}))


class ServiceToggleForm(ServiceReasonForm):
    active = forms.ChoiceField(choices=[('yes', 'Wznów'), ('no', 'Wstrzymaj')], widget=forms.HiddenInput)


class ServiceSettingsForm(ServicePlanForm):
    reason = forms.CharField(label='Uzasadnienie zmiany', max_length=5000, widget=forms.Textarea(attrs={'rows': 2}))

    class Meta(ServicePlanForm.Meta):
        fields = ['title', 'kind', 'requirement', 'coordinator', 'protocol_required', 'email_enabled', 'reminder_days']
