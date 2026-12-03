"""Fixed quality decisions for tests of storage, transport and expiry."""
def accepted(question, text, topic=None):
    return dict(assessment_valid=True,coverage="complete" if question else "none", clarity="clear", intent="answering",
                facts=[dict(topic=topic or question[:200] or "投资轮次", quote=text, use="匹配条件")],
                answer_quote=text if question else "", missing=[], followup="")


def inspect_accepted(data, scope, question, text, **kwargs):
    return accepted(question, text)
