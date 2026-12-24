"""Bounded, causal group-recipient inference.

Replay only source events. Never treat our previous predictions, topic labels
or reply edges inferred by another model as new platform facts. All scores are
heuristics for comparison and abstention, not calibrated probabilities.
"""
from __future__ import annotations

import math
import re


_QUESTION = re.compile(r"[?？]|多少|几点|什么时候|为什么|怎么|哪[个里儿天]|能不能|要不要|[吗呢么][呀啊。！!~～]*$")
_PUBLIC = re.compile(r"^(?:大家|大伙|各位|群友们|兄弟们|朋友们|群里有|有没有人|有人(?:[会能想知在]|.{0,40}[吗么?？])|谁[能会知有来])")
_SUPPLEMENT = re.compile(r"^(?:补充(?:一下)?|我刚才说的|我再说一句|更正|说错了|打错了|还有就是|再补一句)")
_BOUNDARY = re.compile(r"^(?:对了|话说|换个话题|顺便问|另外问|题外话)")
_REACTION = re.compile(r"(?:[哈呵嘿嗯哦啊草艹6h]|好[的吧呀]?|确实|233+|笑死(?:我了)?|对的|是的|ok|收到|表情包?|图片|动画表情)+", re.I)
_NUMBER = r"[零〇一二两三四五六七八九十百千万半\d]"
_TIME = re.compile(_NUMBER + r"\s*(?:点|时|分(?!糖|钱|之|数|贝)|号|月|天)|\d[:：]\d|^(?:今天|明天|后天|周[一二三四五六日末]|今晚|早上|中午|下午|晚上)(?:[，,。！!~～\s]|$)")
_AMOUNT = re.compile(r"(?<![a-zA-Z\d])\d{2,6}(?![a-zA-Z\d])|\d+\s*(?:元|块|万|[kK])|[一二两三四五六七八九十]+[百千万块元]|免费|不要钱")
_YES_NO = re.compile(r"^(?:可以|行[啊呀吧的了]?|不行|没空|有空|能[啊呀]|没问题|不了|不去|来啊|好呀|去啊|不可以)[，,。！!~～\s]*$|(?:可以|有空|没空|不行|没问题)[啊呀。！!~～]*$")


def pure_reaction(text):
    """A standalone burst of laughter, with no words, question or numeric payload."""
    return bool(re.fullmatch(r"(?:哈{3,}|[😂🤣]{2,})[！!。]*", text.strip()))


def _low(text):
    if pure_reaction(text):
        return True
    compact = re.sub(r"[\W_]+", "", text)
    return not compact or bool(_REACTION.fullmatch(compact))


def _question(text):
    if not _QUESTION.search(text):
        return ""
    if re.search("多少钱|价[格钱]|几块|多贵|花了多少|卖多少|买了多少", text):
        return "amount"
    if re.search("几点|什么时候|哪天|多久|几号|哪一[天刻]", text):
        return "time"
    if re.search("吗|要不要|能不能|行不行|可不可以|来不来|去不去", text):
        return "yes_no"
    return "other"


def _answer(text):
    if _question(text) or _PUBLIC.match(text) or _BOUNDARY.match(text) or _low(text):
        return set()
    kinds = set()
    if _TIME.search(text):
        kinds.add("time")
    elif _AMOUNT.search(text):
        kinds.add("amount")
    if _YES_NO.search(text):
        kinds.add("yes_no")
    return kinds


def _direct(row, prior, names, bot):
    """Keep a quotation's source independent of who is being addressed."""
    meta = row.metadata
    quote = str(row.reply_to_id or "")
    quoted = prior.get(quote, "") or (str(meta.get("quoted_author_id") or "") if quote else "")
    mentions = meta.get("actual_mentions", row.mentioned_users) or ()
    ids = list(dict.fromkeys(str(uid) for uid in mentions if uid))
    text = (row.text or "").strip()[:512]
    # Require a distinct vocative, not a third-person reference to the same name.
    name = re.match(r"^@?([^\s,，:：、!?！？]{2,24})(?:[\s,，:：、!?！？]|$)", text)
    owners = names.get(name[1].casefold(), set()) if name else set()
    if len(owners) == 1 and not ids and not _low(name[1]) and not _PUBLIC.match(text):
        ids.extend(owners)
    if bot and not ids and not quote and meta.get("is_wake"):
        ids = [bot]
    if ids:
        return ids, quoted, "explicit_mention" if mentions else "direct_name"
    if quoted:
        return [quoted], quoted, "explicit_reply"
    return [], "", "unresolved_reference" if quote or "[提及]" in text else ""


def _semantic(value):
    if type(value) in (int, float) and 0 <= value <= 1 and math.isfinite(value):
        return float(value)
    return None


def _evidence(rows, actor, bot, bot_names):
    """Track parallel questions. A matching answer closes only its own question."""
    names, prior, opened, events = {}, {}, {}, []
    for alias in bot_names or ():
        if alias and bot:
            names.setdefault(str(alias).strip().casefold(), set()).add(bot)
    for row in rows:
        targets, _, why = _direct(row, prior, names, bot)
        text = (row.text or "").strip()[:512]
        sender = str(row.user_id)
        prior[str(row.msg_id)] = sender
        name = str(row.metadata.get("sender_name") or "").strip().casefold()
        if name and sender:
            names.setdefault(name, set()).add(sender)
        question = _question(text)
        if sender == actor and opened:
            quote = str(row.reply_to_id or "")
            if quote in opened:
                del opened[quote]
            elif not question and not _low(text) and not _PUBLIC.match(text):
                kinds = _answer(text)
                matches = [key for key, (owner, kind) in opened.items()
                           if (owner in targets if targets else not why and kind in kinds)]
                if len(matches) == 1:
                    del opened[matches[0]]
        if sender != actor and question and (actor in targets or "all" in targets or not why):
            opened[str(row.msg_id)] = (sender, question)
        events.append((row, targets, why))
    return events, opened, prior, names


_OPEN_FOLLOWUP = re.compile(
    r"^(?:你们|咱们|我们|你俩|谁|有谁|有没有|有人|诸位|请问各位|求助|群里|全体|"
    r"那(?:大家|各位|你们|谁|有人)|换(?:个|一[个下])?话题|说到别的|再问(?:个|一个)别的|"
    r"(?:他|她|它|他们|她们|那个人|这个人|人家)|@|\[提及\])")
_CHECK_IN = re.compile(
    r"^(?:喂[，, ]*)?(?:你|您)?(?:还|已经|是不是|怎么|咋|为什么|为啥|怎么还|怎么又)?"
    r"(?:在(?:线|这[里儿])?|睡(?:着|觉)?|醒[了着]?|走了|不在|人呢|掉线|忙|看到(?:我|消息)?|听到|"
    r"(?:还)?(?:不|没|没有)(?:理我|回(?:复)?(?:我|消息)?|说话|反应|声音))"
    r"[了没有呢吗嘛么啊呀吧啦哦咯]{0,5}[?？!！~～。…]*$")
_BACKREF = re.compile(
    r"^(?:(?:那|所以|可是|可是那|然后|不过|那请问|那你|你觉得|请问)[，,\s]*)?"
    r"(?:你(?:呢|说|刚才|之前|觉[得着]|认为|怎么|为啥|为什么|能|可以|会|有|还|是|想|要|看)|"
    r"您呢|还有你|然后呢|后来呢|接下来|再然后|刚才你|刚刚你|上面那|上一个|那[个样种些]呢|这[个样种些]呢|这是什么意思|"
    r"还有呢|具体(?:呢|点|说)|能不能|能否|可以再|麻烦再|能再|再说|继续|展开|详细|什么意思|"
    r"为什么|为啥|怎么说|怎么做|怎么办|怎么算|怎么弄|咋办|怎么会|真的吗|真的[?？])")


def _unthreaded_reply(events, actor, bot, limit):
    """A plain bot message needs an immediately preceding, unambiguous call by this actor.

    An old platform export can lack a delivery-to-member field. Accept up to
    three plain bot segments, but never cross a speaker change or another target.
    """
    if len(events) < 2:
        return False
    end = events[-1][0].timestamp
    for row, targets, why in reversed(events[-4:-1]):
        if not 0 <= end - row.timestamp <= limit:
            return False
        if str(row.user_id) == actor:
            return targets == [bot]
        if (str(row.user_id) != bot or row.metadata.get("dialogue_delivered") is False
                or row.metadata.get("trigger_user_id") not in (None, "", actor)):
            return False
        if targets or why:
            return targets == [actor]
    return False


def _followup(events, node, actor, bot, text, active_seconds, question):
    """Find a real address or reply, never the previous estimate. Inferences do not reset the timer."""
    text = text.strip(" ，,")
    if (not text or len(text) > 100 or _BOUNDARY.match(text) or _SUPPLEMENT.match(text)
            or _OPEN_FOLLOWUP.match(text) or _PUBLIC.match(text) or _low(text)
            or re.search(r"(?:大家|各位|群里|有没有人|谁知道|你们|不用回|别回|不必回|算了|换个话题)", text)):
        return None
    probe = bool(_CHECK_IN.fullmatch(text) and (question or re.search(r"在吗|人呢|不回|不理|不说话|没回", text)))
    related = bool(_BACKREF.match(text) or re.match(r"^(?:那[，, ]*你|所以你|你(?:能|可|有|在|喜欢|知道|会))", text))
    # A question mark alone is weak evidence. Look for a personal question,
    # an unresolved check-in, or vocabulary shared with this particular turn.
    personal = bool(question and re.search(r"^(?:(?:那|所以|可是|诶|请问)[，, ]*)?[你您](?!们|俩)", text))
    clarification = bool(re.fullmatch(r"(?:唔|诶|啊|嗯|啥|哈|咦|怎么|什么)[?？]+", text))
    indirect = bool(re.search(r"(?:不知道|想知道|想问|问一下|好奇)你(?:有|想|能|会|在|说|怎么看|觉得)", text))
    if not (probe or related or personal or question or indirect):
        return None
    skipped = 0
    for row, targets, why in reversed(events):
        age = node.timestamp - row.timestamp
        if age > min(30, active_seconds) or age < 0:
            break
        sender = str(row.user_id)
        prior = str(row.text or "").strip()[:512]
        if row.metadata.get("dialogue_delivered") is False:
            return None
        if sender == actor:
            if not targets and not why and not _OPEN_FOLLOWUP.match(prior) and (
                    _CHECK_IN.fullmatch(prior) or _BACKREF.match(prior)):
                continue
            if len(targets) != 1 or targets[0] in {actor, "all"}:
                return None
            target, reason = targets[0], "pending_followup"
        elif (targets == [actor] or (sender == bot and not targets and not why and (
                (row.metadata.get("dialogue_delivered") is True and row.metadata.get("trigger_user_id") == actor)
                or (row is events[-1][0] and not row.metadata.get("trigger_user_id")
                    and _unthreaded_reply(events, actor, bot, min(30, active_seconds)))))):
            target, reason = sender, "reply_followup"
        else:
            # A small, unrelated aside can interrupt the pair. An open question,
            # a new addressee or an unbound bot turn is a competing conversation.
            if (sender == bot or bot in targets or actor in targets or "all" in targets or _PUBLIC.match(prior)
                    or not (_low(prior) or (targets and actor not in targets)) or skipped >= 2):
                return None
            skipped += 1
            continue
        if not target or (target != bot and skipped):
            return None
        echo = False
        if question and len(text) <= 48:
            # Literal content overlap helps elliptical questions such as “显卡保修多久？”.
            terms = re.findall(r"[a-z0-9]{3,}|[\u4e00-\u9fff]{2,}", text.casefold())
            echo = any(t[j:j+2] in prior.casefold() and t[j:j+2] not in
                       {"什么", "怎么", "可以", "这个", "那个", "一个", "知道", "就是", "多少", "时候"}
                       for t in terms for j in range(len(t)-1))
        if not (probe or related or personal or echo or indirect or (
                clarification and reason == "reply_followup" and target == bot and not skipped)):
            return None
        if skipped and not (probe or personal or echo):
            return None
        score = .76 if skipped or not (related or probe or personal) else .84
        return reason, target, str(row.msg_id), score
    return None


def infer(history, node, bot_id, *, bot_names=(), window=12, cache=32, top_k=3,
          active_seconds=120, question_seconds=180, semantic_scores=None, features=None):
    """Evaluate a caller-filtered same-session prefix, without mutating the DAG."""
    actor, bot = str(node.user_id), str(bot_id or "")
    text = (node.text or "").strip()[:512]
    prefix = []
    for row in history:
        if row.msg_id == node.msg_id:
            break
        if row.user_id and 0 <= node.timestamp - row.timestamp <= max(active_seconds, question_seconds):
            prefix.append(row)
    rows = prefix[-max(1, int(cache)):]
    events, opened, prior, names = _evidence(rows, actor, bot, bot_names)
    ids, quoted, direct = _direct(node, prior, names, bot)
    candidates, question_ids = [], []
    plausible = False

    def result(kind, reason, confidence=0., ids=(), support=()):
        return dict(kind=kind, ids=list(ids), confidence=confidence, reason=reason,
                    candidates=candidates, support_ids=list(support), question_ids=question_ids,
                    quoted_author_id=quoted, ambiguous=kind == "unknown",
                    bot_plausible=bool(bot and (bot in ids or plausible)))

    if direct:
        support = [str(node.reply_to_id)] if str(node.reply_to_id or "") in prior else []
        if "all" in ids:
            return result("group", direct, 1., support=support)
        targets = [uid for uid in ids if uid != actor]
        if not targets:
            return result("self", direct, 1., support=support) if ids else result("unknown", direct)
        kind = "quote" if quoted and quoted not in targets else "multi" if len(targets) > 1 else "single"
        return result(kind, direct, 1. if direct != "direct_name" else .9, targets, support)
    def refine(why):
        # The pointer resolves residual attribution only. Keep the explicit
        # address, public, tie, stop and supplement policies above it.
        fallback = result("unknown", why)
        if (not events or semantic_scores is not None or not text or len(node.text) > 512
                or _BOUNDARY.match(text) or _OPEN_FOLLOWUP.match(text)
                or _CHECK_IN.fullmatch(text) or _SUPPLEMENT.match(text)
                or re.search(r"别再?回|不用回|不必回|不要回|换个话题|[＠@]", text)):
            return fallback
        context = [e for e in events[-min(32, max(1, cache)):]
                   if 0 <= node.timestamp - e[0].timestamp <= active_seconds]
        if not context or (len(context) == 1 and context[0][1] != [actor]
                           and not _question(context[0][0].text)):
            return fallback
        if why == "low_information" and (len(opened) > 1 or any(
                r.user_id == bot for r, _, _ in context)):
            return fallback
        if (why == "low_information" and not (
                re.fullmatch(r"好[啊的吧呀]?|收到|好的呀|行|可以|没问题", text.strip("。，！! "))
                and any(targets == [actor] for _, targets, _ in context))):
            return fallback
        try:
            from .thread_context import resolve
            pointer = resolve(context, node, bot, bot_names, features)
        except Exception:
            return dict(fallback, pointer_error=True)
        if not pointer:
            return fallback
        uid, mid = pointer
        matching = [(r, ids, source) for r, ids, source in context
                    if str(r.user_id) == uid and (not mid or r.msg_id == mid)]
        if not matching:
            return fallback
        row, targets, source = matching[-1]
        if ((targets and actor not in targets and "all" not in targets)
                or source == "unresolved_reference"):
            return fallback
        directed = targets == [actor] and source in {"explicit_mention", "explicit_reply"}
        if not mid:
            # A second message by the same speaker can obscure the original
            # sentence. Require an unambiguous contact, keep the anchor empty.
            contacts = {str(r.user_id) for r, ids, code in context
                        if ids == [actor] and code in {"explicit_mention", "explicit_reply"}}
            directed = contacts == {uid}
        if (not mid or why == "low_information") and not directed:
            return fallback
        if uid == bot:
            # The host alone knows whether the outgoing message was delivered,
            # and to whom. A lexical match must not manufacture a bot turn.
            if (row.metadata.get("dialogue_delivered") is not True
                    or row.metadata.get("trigger_user_id") != actor
                    or node.timestamp - row.timestamp > 30):
                return fallback
        if not directed and (not mid or len(context) < 2 or _low(row.text)):
            return fallback
        if uid != bot and any(str(r.user_id) == bot and actor in ids for r, ids, _ in context):
            return fallback
        # An implicit peer link can inform a hint. It can never independently
        # suppress a possible call to the bot or trigger the bot to speak.
        if uid != bot and plausible and not directed:
            return fallback
        score = .84 if directed and mid else .80
        linked = result("single", "thread_reply" if mid else "thread_recipient",
                        score, [uid], [mid] if mid else [])
        linked["bot_plausible"] = uid == bot or plausible
        return linked

    # Different invitation or request phrasings can accept the same bare
    # answer. Recency is not sufficient to distinguish their recipients.
    if (len({user for user, _ in opened.values()}) > 1
            and re.fullmatch(r"(?:我也?|一起)?(?:去|来|参加|有|没有|能|会|可以|行|不去|不了|算我一个)"
                             r"[啦呀啊吧！!。 ]*", text)):
        return result("unknown", "close_candidates")
    if _low(text):
        return refine("low_information")
    if _PUBLIC.match(text):
        return result("group", "open_address", .9)
    if rows and str(rows[-1].user_id) == actor and _SUPPLEMENT.match(text):
        return result("self", "self_supplement", .9, support=[str(rows[-1].msg_id)])

    answers, ranked, previous = _answer(text), {}, {}
    question, boundary = _question(text), _BOUNDARY.match(text)
    # Several interchangeable open questions by one speaker identify the
    # person but do not license choosing the most recent sentence.
    if not question and not boundary and len(opened) > 1:
        same = {(user, kind) for user, kind in opened.values()}
        if len(same) == 1:
            user, kind = next(iter(same))
            if kind in answers:
                question_ids.extend(opened)
                return result("single", "thread_recipient", .80, [user])
    for distance, (row, targets, why) in enumerate(reversed(events)):
        age = node.timestamp - row.timestamp
        sender, mid = str(row.user_id), str(row.msg_id)
        if sender == actor:
            if age <= active_seconds and len(targets) == 1 and targets[0] not in {actor, "all"}:
                previous.setdefault(targets[0], mid)
            continue
        incoming = actor in targets
        pending = opened.get(mid, ("", ""))[1] if age <= question_seconds else ""
        if age > active_seconds and not pending:
            continue
        if pending:
            question_ids.append(mid)
        semantic = _semantic((semantic_scores or {}).get(mid))
        recent = distance < window
        # A purely chronological match or a high rerank score alone cannot decide.
        score = .06 + .09 / (1 + age / 45) + (.10 / (1 + distance / 3) if recent else 0.)
        reason = "recent_speaker"
        if why and not incoming and "all" not in targets:
            score *= .35
        elif pending and pending in answers:
            score += .68 + (.16 if incoming else 0.)
            reason = "question_answer"
        elif pending and answers and pending != "other":
            score *= .5
        elif incoming and not boundary and age <= active_seconds:
            score += .32 if pending else .20
            if recent and not question and pending == "other" and age <= 45:
                score += .25
            reason = "incoming_contact"
        elif pending and not question:
            score += .14
        # Blend after bounding. Clipping a bonus on top of two highly ranked
        # questions would prevent a semantic preference from breaking a tie.
        score = min(.99, score)
        if semantic is not None:
            score = .78 * score + .22 * semantic
        if sender == bot and (incoming or recent and (distance <= 2 or (semantic or 0.) >= .5 or pending)):
            plausible = True
        candidate = dict(user_id=sender, score=round(score, 4), message_id=mid, reason=reason)
        if sender not in ranked or ranked[sender]["score"] < candidate["score"]:
            ranked[sender] = candidate

    if previous and not boundary:
        # Preserve an explicitly established conversation when the same speaker
        # follows up. Never assign the speaker's own message to the other person.
        target, mid = next(iter(previous.items()))
        if target == bot:
            plausible = True
        if target in ranked:
            entry = ranked[target]
            entry["score"] = min(.99, round(entry["score"] + .12, 4))

    followup = _followup(events, node, actor, bot, text, active_seconds, question)
    if followup:
        reason, target, anchor, score = followup
        if not any(k != target and v["score"] >= .74 for k, v in ranked.items()):
            return result("single", reason, score, [target], [anchor])

    ordered = sorted(ranked.values(), key=lambda row: row["score"], reverse=True)
    members = [row for row in ordered if row["user_id"] != bot][:max(1, int(top_k))]
    candidates.extend(row for row in ordered if row["user_id"] == bot or row in members)
    if not ordered:
        return result("unknown", "no_context")
    best = ordered[0]
    if best["score"] < .74 or boundary:
        return refine("weak_evidence")
    if len(ordered) > 1 and best["score"] - ordered[1]["score"] < .13:
        return result("unknown", "close_candidates")
    return result("single", best["reason"], min(.94, best["score"]),
                  [best["user_id"]], [best["message_id"]])
