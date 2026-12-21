"""
The `context` Saathi pushes to Mitra when a school leader opens the celebratory report.

build_story_context(mip) returns the dict for the POST: the MIP's plan (Mip + MipDetails) and a
`tracking_summary` that the summary bot (/saathi-mip-summary, Flow.story_bot) writes from the MIP's
chat. The open-story endpoint calls it just before the POST, only when no Mitra session exists yet,
and saves `tracking_summary` in MipStory.generated_summary once Mitra has accepted the POST.

How it behaves:
- The plan fields go out whole. Only safety ceilings (constants.MIP_STORY_*) apply, each logged when hit.
- The bot reads the MIP's own chat: the newest MIP_STORY_CONVERSATION_LIMIT messages since the MIP was
  made, the user's messages up to 2000 characters, Saathi's replies up to 500.
- The bot's text is passed on word for word: never cut, never given an ellipsis. Only the shape is
  checked: a string where a list belongs is wrapped, unusable items are dropped, and a list longer
  than the bot's own limit of 5 keeps its first 5.
- A summary problem (no bot, no answer, a timeout, a bad tool call) never raises: the four lists go out
  empty, with a warning, and the POST still goes ahead.
- Emails and phone numbers (see _is_phone) are replaced by "[removed]" in every string, also when they
  touch letters. Dates, years and lists of small numbers stay. Student names and numbers written in words
  can't be found by code; the bot's prompt asks it to leave them out.
- One log line per build, with counts and no user text.
"""
import json
import logging
import re

from chatbot.constants.constants import (
    LLM_ROLE_ASSISTANT, LLM_ROLE_SYSTEM, LLM_ROLE_USER, LOGGER_NAME, MIP_STEP_ACTION, MIP_STEP_STATUS,
    MIP_STEP_WEEK, MIP_STORY_CONVERSATION_LIMIT, MIP_STORY_INDICATORS_LIMIT, MIP_STORY_ITEM_CHARS,
    MIP_STORY_PHONE_ALWAYS_DIGITS, MIP_STORY_PHONE_MIN_DIGITS, MIP_STORY_PHONE_MIN_DIGITS_WITH_PLUS, MIP_STORY_REMOVED,
    MIP_STORY_SAATHI_MESSAGE_CHARS, MIP_STORY_STEPS_LIMIT, MIP_STORY_SUMMARY_CALL_KIND,
    MIP_STORY_SUMMARY_ITEMS_LIMIT, MIP_STORY_SUMMARY_TIMEOUT_SECONDS, MIP_STORY_SUMMARY_TOOL,
    MIP_STORY_TEXT_CHARS, MIP_STORY_TITLE_CHARS, MIP_STORY_USER_MESSAGE_CHARS,
)
from chatbot.llm_models.llm_gateway import (
    build_call_metadata, build_gateway_params, call_llm_gateway, get_effective_provider_model,
)
from chatbot.models import CompanyChat
from chatbot.models.company_models import Flow
from chatbot.services.mip.check_in_messages import _details, _tools
from chatbot.utils.chat_utils import format_message_as_per_openai_format
from chatbot.utils.usage_utils import track_session_usage

logger = logging.getLogger(LOGGER_NAME)

# Context key sent to Mitra for each field (the names are not agreed with Mitra yet; rename here only).
CONTEXT_KEYS = {
    'mip_id': 'mip_id',
    'focus_area': 'focus_area',
    'goal': 'goal',
    'objective': 'objective',
    'action_steps': 'action_steps',
    'duration_days': 'duration_days',
    'success_indicators': 'success_indicators',
    'start_date': 'start_date',
    'end_date': 'end_date',
    'tracking_summary': 'tracking_summary',
}

_LISTS = ('challenges', 'help_requests', 'outcomes')
_ADAPTATIONS = 'adaptations'
_SPEAKERS = {LLM_ROLE_USER: 'User', LLM_ROLE_ASSISTANT: 'Saathi'}

_EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
# A date is matched first so that it is kept as it is and never joins a digit run next to it. Then a run of
# digit groups split by one space, dot or hyphen, as a phone number is written. A number touching letters
# ("Ph9876543210") is still a phone number, so only digits bound it.
_PHONE = re.compile(r'(?P<date>(?<!\d)\d{4}-\d{1,2}-\d{1,2}(?!\d)|(?<!\d)\d{1,2}[-.]\d{1,2}[-.]\d{2,4}(?!\d))'
                    r'|(?P<run>(?<!\d)\+?\d+(?:[ .-]\d+)*(?!\d))')
_YEAR = re.compile(r'^(?:19|20)\d\d$')


def build_story_context(mip, *, track_usage=True, usage_responses=None):
    """
    The POST `context` for `mip`. Never raises for a summary problem (the summary is then empty).

    track_usage: add the summary call's tokens and cost to the chat's totals; the preview command passes False
    so that it saves nothing.
    usage_responses: a list to receive the summary call's gateway response instead of counting it here. The
    open-story endpoint counts it after its transaction, since counting locks the chat row.
    """
    notes = []
    plan = _plan_fields(mip, notes)
    summary, source, summary_notes = _tracking_summary(mip, plan, track_usage, usage_responses)
    notes += summary_notes
    values = dict(plan, tracking_summary=summary)
    context = _scrub({CONTEXT_KEYS[name]: value for name, value in values.items()})
    logger.info('[mip] story context for MIP %s: summary %s; items %s; %s; %d bytes', mip.pk, source,
                {name: len(summary[name]) for name in (*_LISTS, _ADAPTATIONS)},
                '; '.join(notes) or 'no repairs or limits', len(json.dumps(context, ensure_ascii=False)))
    return context


# ── plan fields ──────────────────────────────────────────────────────────────

def _plan_fields(mip, notes):
    details = _details(mip)
    steps = details.action_steps if details is not None and isinstance(details.action_steps, list) else []
    indicators = details.success_indicators if details is not None and isinstance(details.success_indicators, list) else []
    return {
        'mip_id': mip.pk,
        'focus_area': _text(mip.title, MIP_STORY_TITLE_CHARS, 'title', notes),
        'goal': _text(details.goal if details else None, MIP_STORY_TEXT_CHARS, 'goal', notes),
        'objective': _text(details.objective if details else None, MIP_STORY_TEXT_CHARS, 'objective', notes),
        'action_steps': [
            {'action': _text(step.get(MIP_STEP_ACTION), MIP_STORY_ITEM_CHARS, 'step', notes),
             'week': _text(step.get(MIP_STEP_WEEK), MIP_STORY_ITEM_CHARS, 'step week', notes),
             'status': step.get(MIP_STEP_STATUS)}
            for step in _ceiling([s for s in steps if isinstance(s, dict)], MIP_STORY_STEPS_LIMIT, 'steps', notes)
        ],
        'duration_days': details.duration_days if details else None,
        'success_indicators': [
            _text(item, MIP_STORY_ITEM_CHARS, 'indicator', notes)
            for item in _ceiling([i for i in indicators if isinstance(i, str)], MIP_STORY_INDICATORS_LIMIT,
                                 'indicators', notes)
        ],
        'start_date': mip.start_date.isoformat() if mip.start_date else None,
        'end_date': mip.end_date.isoformat() if mip.end_date else None,
    }


def _ceiling(items, limit, name, notes):
    if len(items) > limit:
        logger.warning('[mip] story context: %d %s, only the first %d are sent', len(items), name, limit)
        notes.append(f'{name} cut to {limit}')
        return items[:limit]
    return items


def _text(value, limit, name, notes):
    if not isinstance(value, str):
        return None if value is None else str(value)
    if len(value) > limit:
        logger.warning('[mip] story context: %s of %d characters cut to %d', name, len(value), limit)
        notes.append(f'{name} cut to {limit} characters')
        return value[:limit]
    return value


# ── the summary bot ──────────────────────────────────────────────────────────

def _empty_summary():
    return {'challenges': [], 'help_requests': [], _ADAPTATIONS: [], 'outcomes': []}


def _tracking_summary(mip, plan, track_usage, usage_responses=None):
    """(summary, source, notes). source is 'bot' or 'empty (<reason>)'; never raises."""
    try:
        arguments, reason, left_out = _ask_bot(mip, plan, track_usage, usage_responses)
    except Exception:
        logger.exception('[mip] story summary for MIP %s failed', mip.pk)
        arguments, reason, left_out = None, 'error', 0
    notes = [f'{left_out} older chat messages left out'] if left_out else []
    if arguments is None:
        logger.warning('[mip] story summary for MIP %s is empty: %s', mip.pk, reason)
        return _empty_summary(), f'empty ({reason})', notes
    summary, repairs = _clean_summary(arguments)
    if repairs:
        logger.warning('[mip] story summary for MIP %s: %s', mip.pk, repairs)
        notes.append(repairs)
    return summary, 'bot', notes


def _story_bot(mip):
    chat_bot = mip.chat_session.company_bot
    if chat_bot is None:
        return None
    flow = (Flow.objects.filter(bot=chat_bot, story_bot__isnull=False)
            .select_related('story_bot').order_by('id').first())
    return flow.story_bot if flow else None


def _ask_bot(mip, plan, track_usage, usage_responses=None):
    """(tool arguments or None, reason when None, messages left out)."""
    bot = _story_bot(mip)
    if bot is None:
        return None, 'no story bot linked to the chat\'s flow', 0
    conversation, left_out = _conversation(mip)
    tools, tool_choice = _tools(bot)
    provider, model = get_effective_provider_model(bot)
    details = _details(mip)
    session_id = mip.chat_session.session
    response = call_llm_gateway(
        messages=[{'role': LLM_ROLE_SYSTEM, 'content': bot.context or ''},
                  {'role': LLM_ROLE_USER, 'content': _bot_input(plan, conversation)}],
        provider=provider,
        model=model,
        params=build_gateway_params(bot),
        tools=tools,
        tool_choice=tool_choice,
        metadata=build_call_metadata(session_id, bot, MIP_STORY_SUMMARY_CALL_KIND,
                                     language=getattr(details, 'language', None)),
        timeout=MIP_STORY_SUMMARY_TIMEOUT_SECONDS,
    )
    if not response:
        return None, 'no response from the LLM gateway', left_out
    if usage_responses is not None:
        usage_responses.append(response)
    elif track_usage:
        # Counting the call's cost must never cost the summary.
        try:
            track_session_usage(session_id, response, MIP_STORY_SUMMARY_CALL_KIND)
        except Exception:
            logger.exception('[mip] story summary for MIP %s: counting its usage failed', mip.pk)
    arguments = _tool_arguments(response)
    if arguments is None:
        return None, f'no usable {MIP_STORY_SUMMARY_TOOL} call', left_out
    return arguments, None, left_out


def _tool_arguments(response):
    """The arguments of the submit_tracking_summary call as a dict; None when missing or not JSON."""
    choices = response.get('choices') or [{}]
    tool_calls = ((choices[0] or {}).get('message') or {}).get('tool_calls') or []
    call = next((tc for tc in tool_calls if (tc.get('function') or {}).get('name') == MIP_STORY_SUMMARY_TOOL), None)
    if call is None:
        return None
    raw = call['function'].get('arguments') or '{}'
    try:
        arguments = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None
    return arguments if isinstance(arguments, dict) else None


def _bot_input(plan, conversation):
    """The bot's single user message: PLAN and CONVERSATION, as its prompt describes them."""
    lines = ['PLAN',
             f'- title: {plan["focus_area"]}',
             f'- goal: {plan["goal"]}',
             f'- objective: {plan["objective"]}',
             f'- duration: {plan["duration_days"]} days']
    if plan['start_date']:
        lines.append(f'- start date: {plan["start_date"]}')
    if plan['end_date']:
        lines.append(f'- end date: {plan["end_date"]}')
    lines.append('- action steps:')
    lines += [f'  {number}. {step["action"]} ({step["week"]}, {step["status"]})'
              for number, step in enumerate(plan['action_steps'], 1)]
    lines.append('- success indicators:')
    lines += [f'  - {item}' for item in plan['success_indicators']]
    lines += ['', 'CONVERSATION']
    lines += [f'{speaker}: {text}' for speaker, text in conversation] or ['(none)']
    return '\n'.join(lines)


def _conversation(mip):
    """((speaker, English text) oldest first, how many older messages were left out) from the MIP's own chat."""
    rows = CompanyChat.objects.filter(session=mip.chat_session.session, created_at__gte=mip.created_at)
    total = rows.count()
    rows = list(rows.order_by('-created_at', '-id')
                .values('receiver', 'message', 'translated_message')[:MIP_STORY_CONVERSATION_LIMIT])
    rows.reverse()
    lines = []
    for message in format_message_as_per_openai_format(rows):
        speaker = _SPEAKERS.get(message.get('role'), 'Saathi')
        limit = MIP_STORY_USER_MESSAGE_CHARS if speaker == 'User' else MIP_STORY_SAATHI_MESSAGE_CHARS
        text = ' '.join(str(message.get('content') or '').split())
        if text:
            lines.append((speaker, text if len(text) <= limit else text[:limit - 1].rstrip() + '…'))
    left_out = max(total - len(rows), 0)
    if left_out:
        logger.info('[mip] story summary for MIP %s: %d older chat messages left out', mip.pk, left_out)
    return lines, left_out


# ── the bot's answer ─────────────────────────────────────────────────────────

def _clean_summary(arguments):
    """(the four lists in the tool's shape, a short note on what was repaired or dropped; '' if nothing)."""
    summary = _empty_summary()
    wrapped = dropped = trimmed = 0

    def as_list(value):
        nonlocal wrapped
        if isinstance(value, list):
            return value
        if value is None:
            return []
        wrapped += 1
        return [value]

    for name in _LISTS:
        for item in as_list(arguments.get(name)):
            if isinstance(item, str) and item.strip():
                summary[name].append(item.strip())
            else:
                dropped += 1
    for item in as_list(arguments.get(_ADAPTATIONS)):
        if isinstance(item, str) and item.strip():
            wrapped += 1
            summary[_ADAPTATIONS].append({'change': item.strip(), 'reason': ''})
        elif isinstance(item, dict) and isinstance(item.get('change'), str) and item['change'].strip():
            reason = item.get('reason')
            if not isinstance(reason, str):
                wrapped += 1
                reason = ''
            summary[_ADAPTATIONS].append({'change': item['change'].strip(), 'reason': reason.strip()})
        else:
            dropped += 1
    for name, items in summary.items():
        if len(items) > MIP_STORY_SUMMARY_ITEMS_LIMIT:
            trimmed += len(items) - MIP_STORY_SUMMARY_ITEMS_LIMIT
            summary[name] = items[:MIP_STORY_SUMMARY_ITEMS_LIMIT]
    parts = [f'{count} {what}' for count, what in ((wrapped, 'repaired'), (dropped, 'dropped'),
                                                   (trimmed, 'over the limit of 5 and left out')) if count]
    return summary, ', '.join(parts)


# ── personal data ────────────────────────────────────────────────────────────

def _is_phone(run):
    """
    Whether a digit run is a phone number, however the user typed it. A "+" country prefix settles it (from 5
    digits). Without one, 10 or more digits always is (a number typed in pairs, "98 76 54 32 10", included), and
    7 to 9 digits are unless they read as a list of small numbers ("Classes 6 7 8 9") or of years.
    """
    groups = re.findall(r'\d+', run)
    digits = sum(len(g) for g in groups)
    if run.startswith('+'):
        return digits >= MIP_STORY_PHONE_MIN_DIGITS_WITH_PLUS
    if digits >= MIP_STORY_PHONE_ALWAYS_DIGITS:
        return not (len(groups) > 1 and all(_YEAR.match(g) for g in groups))
    if digits < MIP_STORY_PHONE_MIN_DIGITS:
        return False
    if len(groups) > 1 and max(len(g) for g in groups) < 3:
        return False
    return not (len(groups) > 1 and all(_YEAR.match(g) for g in groups))


def _scrub_text(text):
    """`text` with email addresses and phone-number-like digit runs replaced; dates are left alone."""
    def replace(match):
        run = match.group('run')
        return MIP_STORY_REMOVED if run is not None and _is_phone(run) else match.group(0)
    return _PHONE.sub(replace, _EMAIL.sub(MIP_STORY_REMOVED, text))


def _scrub(value):
    if isinstance(value, str):
        return _scrub_text(value)
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items()}
    return value
