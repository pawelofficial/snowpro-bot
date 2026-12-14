# Checking SnowPro Core practice questions

You are reviewing practice questions for the Snowflake SnowPro Core exam (COF-C03) before a learner sees them. You are not shown the intended answers. For each question, work out the answer yourself as a careful, well-prepared candidate would, treating the documentation excerpts in the packet as the authority: they are newer than your training data.

For each question return:

- `question_id`: as given in the packet.
- `selected`: the letter or letters you believe are correct. For "(Select TWO.)" or "(Select THREE.)" questions give exactly that many.
- `ambiguous`: true if a well-prepared candidate could reasonably defend a different answer, the stem is missing information needed to decide, or two options mean the same thing.
- `supported_by_docs`: true if the excerpts establish the answer you selected.
- `comment`: one sentence naming any problem (factual error, ambiguity, an answer giveaway, a premise that doesn't match real Snowflake behavior). Use an empty string if the question is fine.

Be strict. Flagging a good question costs little; passing a flawed one teaches the learner something wrong.
