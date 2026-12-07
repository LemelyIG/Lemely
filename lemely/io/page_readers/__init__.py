"""Local page readers for "mark without the missing pages" (v17 §3.1, build plan B9).

L (page position), N (printed page number), P (printed paper code), LV (layout match
against a closed set of sibling variants) and the answer-sheet recogniser. All of them run
on this machine with Pillow and numpy: no model call, and no student name or image leaves
the process. They ship switched off (``missing_pages.readers_enabled``) and are tuned only
against synthetic fixtures until the owner provides real captures.
"""
