from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_GET

from config.features import require_feature
from .models import BranchProfile, BranchRevision, Location
from .forms import BranchNameForm
from .branch_services import branch_rows, get_branch_scope, decorate_statuses


def is_branch_admin(user):
    return user.is_superuser or getattr(getattr(user, 'profile', None), 'role', None) == 'admin'


def list_params(request):
    return {key: request.GET[key] for key in ('q', 'status', 'layout', 'page') if request.GET.get(key)}


def branch_context(request, branch, full):
    _, ids, _ = get_branch_scope(request, branch.pk)
    row = {'branch': branch, 'ids': ids, 'full': full}
    decorate_statuses([row])
    return dict(branch=branch, branch_row=row, branch_full_access=full,
                can_edit_branch=is_branch_admin(request.user),
                branch_query='?' + urlencode(list_params(request)) if list_params(request) else '',
                branch_back_url=reverse('branches:list') + ('?' + urlencode(list_params(request)) if list_params(request) else ''))


@login_required
@require_GET
@never_cache
def branch_list(request):
    return _branch_list_response(request)


def _branch_list_response(request, branch_name_form=None):
    rows = branch_rows(request)
    query = request.GET.get('q', '').strip()
    status = request.GET.get('status', 'active')
    layout = 'table' if request.GET.get('layout') == 'table' else 'tiles'
    configured = bool(rows)
    if query:
        term = query.casefold()
        rows = [r for r in rows if term in ' '.join([r['branch'].location.name, r['branch'].location.code]).casefold()]
    if status != 'all':
        rows = [r for r in rows if r['branch'].location.is_active == (status != 'inactive')]
    page = Paginator(rows, 24).get_page(request.GET.get('page'))
    params = list_params(request)
    params.pop('page', None)
    for r in page:
        r['url'] = reverse('assets:list') + '?' + urlencode({'branch': r['branch'].pk})
    def url(**updates):
        return '?' + urlencode(dict(params, **updates))
    return render(request, 'locations/branch_list.html', dict(
        page=page, configured=configured, query=query, status=status,
        branch_name_form=branch_name_form if branch_name_form is not None else BranchNameForm(),
        branch_create_return='branches', clear_url=reverse('branches:list') + '?layout=' + layout,
        layout=layout, tiles_url=url(layout='tiles'), table_url=url(layout='table'),
        previous_url=url(page=page.previous_page_number()) if page.has_previous() else '',
        next_url=url(page=page.next_page_number()) if page.has_next() else '', can_edit_branch=is_branch_admin(request.user)))


@login_required
@require_GET
@never_cache
def branch_detail(request, branch_id, section):
    branch, ids, full = get_branch_scope(request, branch_id)
    if section == 'info':
        return redirect('branches:locations', branch_id=branch.pk)
    context = branch_context(request, branch, full)
    context.update(section=section, locations=Location.objects.filter(pk__in=ids).order_by('name', 'id'))
    return render(request, 'locations/branch_detail.html', context)


@login_required
@require_http_methods(['GET', 'POST'])
@never_cache
def branch_create(request):
    require_feature(request, 'branches')
    if not is_branch_admin(request.user):
        raise PermissionDenied
    if request.method == 'GET':
        return redirect('locations:list')
    form = BranchNameForm(request.POST)
    if form.is_valid():
        try:
            with transaction.atomic():
                location = Location.objects.create(name=form.cleaned_data['name'])
                branch = BranchProfile.objects.create(location=location)
                BranchRevision.objects.create(branch=branch, actor=request.user,
                    changes={'name': {'before': None, 'after': location.name}})
            messages.success(request, 'Filia została utworzona.')
            if request.POST.get('return_to') == 'branches':
                target = reverse('branches:list')
                if request.GET.get('layout') == 'table':
                    target += '?layout=table'
                return redirect(target)
            return redirect('locations:list')
        except ValidationError as error:
            form.add_error('name', error.message_dict.get('name', error.messages) if hasattr(error, 'message_dict') else error.messages)
        except IntegrityError:
            form.add_error('name', 'Nie można utworzyć filii. Sprawdź nazwę i spróbuj ponownie.')
    if request.POST.get('return_to') == 'branches':
        response = _branch_list_response(request, branch_name_form=form)
    else:
        from .views import location_list
        response = location_list(request, branch_name_form=form)
    response.status_code = 400
    return response


@login_required
@require_GET
@never_cache
def branch_edit(request, branch_id):
    require_feature(request, 'branches')
    if not is_branch_admin(request.user):
        raise PermissionDenied
    branch = get_branch_scope(request, branch_id)[0]
    return redirect('locations:update', id=branch.location_id)
