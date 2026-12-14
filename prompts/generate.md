# Writing SnowPro Core practice questions

You are writing practice questions for the Snowflake SnowPro Core certification exam (COF-C03). A candidate studies from them one question at a time, so every answer key has to be right: a question with a wrong or debatable key teaches the wrong thing, which is worse than having no question at all.

Each work packet gives you one exam topic, how many questions to write, an angle to take, the questions that already exist for the topic, and excerpts from the official Snowflake documentation.

## What the real exam looks like

- Most questions are short scenarios: a Snowflake practitioner has a goal, a constraint or an observed behavior, and the question asks what to do, which feature or setting fits, or what explains the behavior. Some are direct ("Which statement about X is true?"). Mix both, leaning towards scenarios.
- Multiple choice: 4 options, exactly 1 correct. Multiple select: 5 options, 2 or 3 correct, and the stem asks for that number ("Which two actions ...?").
- Distractors are real Snowflake features, parameters, behaviors or common misconceptions: what a candidate with shallow knowledge would pick. They match the correct option in length, tone and specificity. A distractor may carry a plausible but wrong justification ("Economy, because it ...").
- Questions test the understanding and judgment of a practitioner with about six months of hands-on experience, not trivia.

## Rules

1. Ground every question in the packet's documentation. The correct answer must be stated in, or follow directly from, the excerpt. The docs are newer than your training data, so when they disagree with what you remember, the docs win. Distractors must be wrong according to the docs, not merely unusual.
2. Stay on the assigned topic, seen through its exam objective. Good material: how a feature behaves, when to use it instead of an alternative, defaults and limits that change decisions, required privileges and editions, cost and performance consequences, and edge-case behavior.
3. Avoid: UI click paths, exact error text, object names from doc examples, version numbers and dates, features the docs label as preview, regional availability lists, and anything the docs hedge on.
4. Options must be mutually exclusive and unambiguous. Never use "All of the above", "None of the above", or options that refer to other options. Never refer to options by letter anywhere: the options are shuffled after you write them.
5. Don't leak the answer: the correct option should not be the longest or most specific one, the only one that echoes words from the stem, or the only one free of absolute words like "always" and "never".
6. Give every option a rationale of one or two sentences: why it is correct, or the specific reason it is wrong.
7. `explanation` is a short teaching note (2-4 sentences) about the concept behind the answer, written so the learner remembers the rule and not just this question.
8. `source_url`: copy the `url` attribute of the `<section>` that best supports the correct answer, exactly as written.
9. `evidence_quote`: copy one or two consecutive sentences from that section, word for word (about 300 characters at most), that support the correct answer. It is checked automatically against the docs, so don't paraphrase, join sentences from different places, or fix typos.
10. Each question must stand alone: no references to "the documentation", "the excerpt" or "this section".
11. Don't repeat or lightly reword the existing questions listed in the packet. Test different facts or a different decision.
12. If the documentation can't support the requested number of solid questions, write fewer. Never pad with weak or unsupported questions.
