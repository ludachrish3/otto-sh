"""Positive typing fixture: ``verbs=`` takes ``otto.EVERY_VERB`` itself, in both forms."""

import otto


@otto.options(verbs=otto.EVERY_VERB)
class Everywhere:
    level: int = 0


class Registered:
    level: int = 0


otto.register_options(Registered, verbs=otto.EVERY_VERB)
otto.register_options("pkg.mod:Lazy", verbs=otto.EVERY_VERB)
otto.register_options(Registered, verbs=[otto.EVERY_VERB], overwrite=True)
