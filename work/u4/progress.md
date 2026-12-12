# U4 progress (#248, #394, #395) — removed before merge

- #248 done: review item outside caller scope -> same 404 + same body as unknown id
  (detail, resolve, dismiss, crop, page); bulk-approve reports "not_found" not "forbidden".
- #394 done: student detail openReviews and student paper answersToReview skip attempts
  unshared from every caller class rostering the student (queue's R8 rule).
- #395 done: 3 tests in tests/test_web_class_exams.py.
- Green: test_web_review, test_review_repo, test_class_unshare, test_web_class_exams,
  exam_cells_repo, student_detail_redesign, student_paper_reason, teacher_review_total,
  released_copy_reasons. mypy, pyright, lint-imports clean.
- Next: remaining caller test files, pre-commit --all-files, PR.
