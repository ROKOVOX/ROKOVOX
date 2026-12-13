"""Approved local frames only. Offline candidate files are NEVER imported here.

Hard approval basis: user's L2 semantic directions, narrowed to whole utterances;
inflected outputs implement the explicitly required grammatical agreement.
Soft approval basis: accepted L1, with L10 excluded and L13 explicitly corrected.
"""
from dataclasses import dataclass
from .lexicon_mode import LexiconMode


@dataclass(frozen=True)
class Rule:
    rule_id: str
    version: int
    mode: LexiconMode
    source: str
    output: str
    context: str
    approval_basis: str
    status: str = 'pending'


def approved(rule_id, mode, source, output, context, basis):
    return Rule(rule_id, 1, mode, source, output, context, basis, 'approved')


APPROVED_RULES = (
    approved('H01', LexiconMode.HARD, 'Блин, опять не заводится!', 'Блять, опять не заводится!', 'Frustration about engine not starting; not food.', 'L2 user direction: блин'),
    approved('H02', LexiconMode.HARD, 'Чёрт, мы опоздали!', 'Пиздец, мы опоздали!', 'Negative exclamation about being late.', 'L2 user direction: чёрт'),
    approved('H03', LexiconMode.HARD, 'Чёрт, нас заметили!', 'Сука, нас заметили!', 'Alarm exclamation, not a person being named.', 'L2 user direction: чёрт'),
    approved('H04', LexiconMode.HARD, 'Ничего себе, какая тачка!', 'Ебать, какая тачка!', 'Explicit exclamatory surprise; not nothing-for-yourself.', 'L2 user direction: ничего себе'),
    approved('H05', LexiconMode.HARD, 'Вау, какая тачка!', 'Ебать, какая тачка!', 'Explicit exclamatory surprise.', 'L2 user direction: вау'),
    approved('H06', LexiconMode.HARD, 'Ты чего ко мне пристал?', 'Ты чего до меня доебался?', 'Direct reproach about intrusive behavior; masculine verb.', 'L2 user direction: пристал and grammatical government'),
    approved('H07', LexiconMode.HARD, 'Ты ко мне пристала?', 'Ты до меня доебалась?', 'Intrusive behavior; preserve feminine verb.', 'L2 user direction: пристал and agreement'),
    approved('H08', LexiconMode.HARD, 'Не суй своё лицо куда не просят.', 'Не суй своё ебало куда не просят.', 'Rude dismissive directive; preserve negation, not anatomy/identity.', 'L2 user direction: лицо in rude characterization'),
    approved('H09', LexiconMode.HARD, 'Ты мне надоел.', 'Ты меня заебал.', 'Affirmative annoyance; masculine, dative becomes accusative.', 'L2 user direction: надоел and government'),
    approved('H10', LexiconMode.HARD, 'Ты мне надоела.', 'Ты меня заебала.', 'Affirmative annoyance; feminine agreement.', 'L2 user direction: надоел and agreement'),
    approved('H11', LexiconMode.HARD, 'Вы мне надоели.', 'Вы меня заебали.', 'Affirmative annoyance; plural/formal agreement.', 'L2 user direction: надоел and agreement'),
    approved('H12', LexiconMode.HARD, 'Мне надоела эта работа.', 'Меня заебала эта работа.', 'Annoyance with work; preserve feminine subject and demonstrative.', 'L2 user direction: надоел and government'),
    approved('S01', LexiconMode.SOFT, 'И пока я, блять, не выясню, где он и чё случилось,', 'И пока я не выясню, где он и чё случилось,', 'Remove parenthetical expletive only; unfinished condition stays.', 'Accepted L1 L11'),
    approved('S02', LexiconMode.SOFT, 'Конечно, блять, в курсе.', 'Конечно, в курсе.', 'Parenthetical expletive; certainty unchanged.', 'Accepted L1 L12'),
    approved('S03', LexiconMode.SOFT, 'Но беспокоится только о своей жопе.', 'Но думает только о своей шкуре.', 'Approved figurative selfishness expression; keep только.', 'User exact L13 Soft correction'),
    approved('S04', LexiconMode.SOFT, 'Ещё раз меня наебёшь — пожалеешь.', 'Ещё раз меня обманешь — пожалеешь.', 'Keep condition and threat; soften deception verb only.', 'Accepted L1 L14 synthetic control'),
    approved('S05', LexiconMode.SOFT, 'Да ну нахуй, это твоя тачка?!', 'Да ну, это твоя тачка?!', 'Exclamatory question, not a command to go away.', 'Accepted L1 L15 synthetic control'),
)
