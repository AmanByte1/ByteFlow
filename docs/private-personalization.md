# Private personalization (opt-in local plain conversation)

The existing `byteflow.profile.Profile` stores automatically distilled facts.
This independent feature does not migrate or use those facts automatically,
does not scan files, and does not use the saved-memory store as prompt input.

1. Put a reviewed JSON file in an owner-controlled private application data
   directory outside the source repository. Do not commit the file, place it
   in public sync locations or include other people's details. The feature
   defaults off. Example schema (not a real user's profile):

   ```json
   {
     "display_name": "Example",
     "language": "English",
     "timezone": "Asia/Kolkata",
     "interests": ["Programming"],
     "preferences": ["Short and concrete answers"],
     "projects": ["Personal offline AI assistant"],
     "work_context": ["Python development"]
   }
   ```

   All fields optional, at least one required. Scalar strings max 100
   characters; list fields max 12 nonempty strings each, max 500 characters
   per item; JSON file max 16 KiB. Unknown/duplicate fields and obvious
   credentials/contact patterns are rejected. Automated secret detection
   isn't exhaustive: the owner must review the file. Do not store passwords,
   tokens, private keys, phone/email, financial or sensitive identifiers.

2. Only trusted desktop settings should construct:

   ```python
   from byteflow.private_personalization import (
       PersonalizationConfig, PersonalizedLocalChat
   )

   local_chat = PersonalizedLocalChat(PersonalizationConfig(
       profile_path="C:/Users/example/AppData/Local/ByteFlow/private-profile.json",
       enabled=True,
       model="llama3",
       endpoint="http://127.0.0.1:11434",
   ))
   output = local_chat.reply("What should I focus on today?")
   ```

   This sends the reviewed profile only to an explicitly specified literal
   IP loopback Ollama origin; the selected model must appear in the local tags
   response, have nonzero local size and a valid digest, and lack cloud
   markers. Ambient proxies, HTTP redirects and ambient model provider
   settings are ignored. The feature assumes the locally running Ollama
   process is trusted; the HTTP metadata check cannot prove that a malicious
   local service won't forward data elsewhere. Never expose this feature
   through remote/LAN access.

3. Show output only in the local plain-chat surface (not the tool planner).
   The caller can pass `history=((role, content), ...)` (up to 6 trusted
   local-only user/assistant messages, 4000 characters each). Keep that
   transcript separate: never persist it into a shared chat store or use it
   in a remote provider, task planner, connector, debug/telemetry log, or
   model-switch fallback. On switching to a remote provider clear or
   isolate local profile history, and do not reuse previous assistant answers
   that may contain private context. The helper neither executes tools nor
   grants authority, and its model-generated output must not be treated as
   a command. Turn off by not invoking the helper and remove the local JSON
   to delete the source profile.

The loopback request path is exercised against an actual local HTTP fixture,
including rejects for redirects, cloud model metadata and invalid profiles.
No real account or private profile is used in testing.

The helper also implements `dialogue(messages, system)` so it can be used
as the model adapter of a separate local-only `Conversation` instance.
This adapter reads at most the last six prior turns, uses its own fixed
system message rather than the supplied system text, and never exposes
planner/model-selection methods. Do not switch that Conversation instance
to a remote provider: create a fresh ordinary conversation instead (or
discard all profile-derived history with a trusted reset before switching).
The UI's existing cancellation invalidates late output; cancellation is
not a promise to abort an already in-flight local HTTP request.
