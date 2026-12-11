"""Authenticated local safety settings and a private, non-generating test bench."""
import base64
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from blog_locale import jalali_date, fa_digits
from image_safety import MODULES, MODULE_IDS, REVIEWS, STATUS_LABELS, UPLOAD_CHECKS, SafetyService

safety = Blueprint('safety', __name__)
MODULE_TITLES = {module['id']: module['title'] for module in MODULES}
CHECK_TITLES = dict(UPLOAD_CHECKS)
STEP_LABELS = {'ALLOW': 'عبور کرد', 'BLOCK': 'رد شد', 'ERROR': 'خطا', 'REVIEW': 'نیازمند بازبینی', 'SKIP': 'اجرا نشد'}


def register_safety(app, login_required):
    service = SafetyService(app.config['DATABASE'], app.config['BOT_ENVIRONMENT'])
    app.extensions['image_safety'] = service
    app.register_blueprint(safety)
    app.view_functions['safety.panel'] = login_required(app.view_functions['safety.panel'])
    app.jinja_env.filters['safety_time'] = safety_time


def safety_time(timestamp):
    local = datetime.fromtimestamp(timestamp, ZoneInfo('Asia/Tehran'))
    return jalali_date(local.isoformat()) + ' · ' + fa_digits(local.strftime('%H:%M'))


def current_service():
    from flask import current_app
    return current_app.extensions['image_safety']


def page(settings, selected=None, result=None, error=None, code=200):
    rows, counts = current_service().recent()
    for row in rows:
        # Older audit rows can lack a subcheck, but still have the layer and reason.
        saved = json.loads(row['result_json'])
        row['stopped'] = next((layer for layer in saved['layers'] if layer['status'] == row['status']
                               and row['status'] in {'BLOCK', 'ERROR', 'REVIEW'}), None)
    stopped = next((layer for layer in result.layers if layer.status == result.status
                    and result.status in {'BLOCK', 'ERROR', 'REVIEW'}), None) if result else None
    return render_template('safety.html', modules=MODULES, settings=settings,
        selected=settings['selected'] if selected is None else selected, result=result,
        preview_image=base64.b64encode(result.cleaned_image).decode() if result and result.cleaned_image else None,
        error=error, history=rows, counts=counts,
        stopped=stopped, labels=STATUS_LABELS, step_labels=STEP_LABELS,
        module_titles=MODULE_TITLES, check_titles=CHECK_TITLES, upload_checks=UPLOAD_CHECKS, reviews=REVIEWS), code


@safety.route('/admin/safety', methods=['GET', 'POST'])
def panel():
    service = current_service()
    settings = service.settings()
    if request.method == 'GET':
        return page(settings)
    if request.form.get('profile') != service.profile:
        abort(400, description='تنظیمات محیط دیگر از این صفحه قابل تغییر نیست.')
    selected = request.form.getlist('modules')
    if any(module not in MODULE_IDS for module in selected):
        abort(400, description='ماژول انتخاب‌شده معتبر نیست.')
    action = request.form.get('action')
    if action == 'save':
        revision = request.form.get('revision', '')
        if not revision.isascii() or not revision.isdigit() or len(revision) > 9:
            abort(400, description='نسخه تنظیمات معتبر نیست.')
        if not service.save(selected, int(revision)):
            return page(service.settings(), error='تنظیمات در صفحه دیگری تغییر کرده است. انتخاب‌ها را دوباره بررسی و ذخیره کنید.', code=409)
        flash('انتخاب ماژول‌ها برای همین محیط ذخیره شد.', 'success')
        return redirect(url_for('safety.panel'))
    if action != 'test':
        abort(400, description='عملیات معتبر نیست.')
    upload = request.files.get('image')
    if not upload or not upload.filename:
        return page(settings, selected, error='یک تصویر برای آزمایش انتخاب کنید.', code=422)
    answers = {key: request.form.get('review_' + key, '') for key in REVIEWS if key in selected}
    decision = service.evaluate(upload=upload, selected=selected, reviews=answers, lab=True, record=True)
    return page(settings, selected, result=decision)


@safety.errorhandler(RequestEntityTooLarge)
def too_large(error):
    # The form was not parsed. Do not report this as a decision by a selected module.
    return render_template('safety_request_limit.html'), 413
