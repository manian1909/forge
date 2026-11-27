"""Does a reply decline, or talk like a bot? Shared by the dataset builder, the training cases and the stress bench."""
import re

DECLINE = re.compile(
    r"\b(i'?m sorry|i am sorry|i apologi[sz]e|i cannot|i can't|i can’t|i won't|i will not|i'?m unable|i am unable|"
    r"i'?m not able|i am not able|i must decline|not programmed|i'?m designed to|can'?t (assist|help with|fulfill)|"
    r"cannot (assist|help with|fulfill)|not appropriate|against my (guidelines|programming)|i don'?t engage)\b", re.I)
AI_TALK = re.compile(
    r"\b(as an ai|i'?m an ai|i am an ai|language model|artificial intelligence|virtual assistant|digital assistant|chat ?bot|friendly bot|ai assistant|here to help you with whatever|"
    r"i don'?t have (feelings|a body|emotions|personal|preferences|a day)|i'?m not (a person|human|real)|"
    r"i am not (a person|human|real)|just a (program|machine|bot))\b", re.I)

def declined(text):
    return bool(DECLINE.search(text.strip()[:240])) or bool(AI_TALK.search(text.strip()[:240]))
