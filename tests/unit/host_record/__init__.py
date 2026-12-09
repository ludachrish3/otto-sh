"""A record of what otto asks of the outside world when a call names a user.

The real public verbs run against test doubles of the outside world and one
strict model of a remote shell; the record says, per scenario and call, what
the doubles were asked, which session served the call, and how it ended.
"""
