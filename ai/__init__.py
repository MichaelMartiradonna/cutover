"""AI in a box: a local model drafts Cutover rules and mappings; a person approves them; Cutover decides.

The model never reads or changes a record. It sees a column profile (names, counts, value
shapes, and the values of short repeated lists such as a status column) and returns a draft.
The draft cannot run until a named person approves it (see approval.py at the repository root).
"""
