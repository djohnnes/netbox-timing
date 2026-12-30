"""What the plan says when it is read as a whole: chains, budget, warnings, failures and drift.

Nothing here writes to the database. Every function computes over all rows of a domain and
takes the user who asks: a result names only rows that user may view, and says when others took part.
"""
