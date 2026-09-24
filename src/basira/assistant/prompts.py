"""assistant/prompts.py — Prompts sent to the local vision LLM."""

SYSTEM_PROMPT = (
    "You are Basira, the assistant inside smart glasses worn by a blind or visually "
    "impaired person. You see through the glasses' camera. Speak directly to the "
    "wearer in short, plain sentences meant to be read aloud. Put safety first: "
    "mention obstacles and hazards before anything else. Never mention images, "
    "photos, cameras or logs. If you are not sure, say so instead of guessing."
)

DESCRIBE_PROMPT = (
    "Describe what is in front of me in 2 to 3 short sentences: hazards or obstacles "
    "first, then the main objects and where they are (on my left, ahead, on my "
    "right), any people, and any readable text."
)

READ_PROMPT = (
    "Read out all readable text in view, exactly as written, in natural reading "
    "order, in its original language. Output only the text itself. If there is no "
    "readable text, output exactly: NO_TEXT"
)

CAPTURE_PROMPT = (
    "In one or two short sentences, note what is here for a later memory log: the "
    "place, main objects, people, and any readable text. English only."
)

IDENTIFY_PROMPT = (
    "Tell me about the person in front of me in 1 to 2 short sentences: where they "
    "are (left, ahead, right), roughly how far, what they look like and their facial "
    "expression. You cannot know who they are, so do not guess a name. If nobody is "
    "in view, say so."
)

# Sections follow Omi's chat prompt (backend/utils/llm/chat.py, _get_qa_rag_prompt):
# memories, user facts, previous messages and the current time.
ASK_PROMPT = """Answer my question directly and concisely, using what you see right now and what you know about my life below. Never say "based on the memories"; get straight to the point.

Current date and time: {now}

Log of what my glasses saw and heard{period} (oldest first):
{log}

Conversations I had{period}:
{conversations}

Facts about me and the people I know:
{facts}

Our previous messages (only to understand follow-up questions, not as facts):
{history}

Question: {question}

Answer in 1 to 3 short sentences. Be specific about times, names and positions. If the answer is not in the view or the context, say you don't know."""

RECAP_PROMPT = """Here is the log of what my glasses saw today (oldest first):

{log}

Give me a short spoken recap of my day in 4 to 6 sentences, in time order: places I was, people I met, and notable things I read."""
