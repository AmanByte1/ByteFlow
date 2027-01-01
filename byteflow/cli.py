import os
import click
from .agent import Agent, DEFAULT_PERSONALITY
from . import __version__
from .providers.ollama_provider import OllamaProvider, OllamaProviderError
from .providers.factory import create_provider
from .providers.nvidia_provider import NVIDIAProviderError
from .builtin_tools import register_builtin_tools
from .desktop_tools import register_desktop_tools, launch, list_shortcuts

DEFAULT_MEMORY_PATH = os.path.join(
    os.path.expanduser("~"), ".byteflow", "memory.json"
)


def _ensure_memory_dir(path):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)


def _load_extensions(agent, skip_default=False, extra_paths=None):
    """
    Load extensions onto `agent` and print a one-line status per
    extension (loaded or failed-with-reason) - visibility matters here
    since a silently-failed extension (missing dependency, etc) would
    otherwise look identical to "there was nothing to load".
    """
    from .extension_loader import load_all_extensions, default_extensions_dir

    extensions_dir = None if skip_default else default_extensions_dir()
    reports = load_all_extensions(agent, extensions_dir=extensions_dir, extra_paths=extra_paths)

    for r in reports:
        if r["status"] == "loaded":
            click.echo(f"[extension] loaded: {r['name']}")
        else:
            click.echo(f"[extension] failed: {r['name']} - {r['error']}")

    return reports


@click.group(no_args_is_help=True)
@click.version_option(version=__version__, prog_name="ByteFlow")
def cli():
    """
    ByteFlow - a local-first AI agent framework powered by Ollama, with optional NVIDIA API access.

    \b
    Start here:
      byteflow doctor                         check local setup without inference
      byteflow start                          launch laptop chat UI and core
      byteflow start --browser                opt-in browser lab with manual approvals
      byteflow browse https://example.com      control Chromium from your terminal
      byteflow task --help                     create/resume persistent browser tasks
      byteflow workspace --help                research a local project and draft reports
      byteflow schedule --help                 schedule local read-only web checks
      byteflow start --lan                    phone UI on trusted local Wi-Fi
      byteflow chat "hello"                    plain conversation

    Advanced commands:
      byteflow run "add 10 and 20"              tools + chat fallback
      byteflow code "write a prime checker"     generate & run Python
      byteflow chat "explain recursion"         plain conversation
      byteflow memory --search "my dog"         search past conversations
      byteflow profile                          see what it's learned about you
      byteflow tune my-buddy                    bake facts into a real Ollama model
      byteflow post "launching my project"      draft + stage a social post
      byteflow open youtube                     open an app/site by shortcut name
      byteflow companion                        launch the desktop robot character
      byteflow companion --voice                ...with voice input/output (offline)

    \b
    Run any command with --help for its full options, e.g.:
      byteflow run --help
    """
    pass


def _select_provider(provider, model):
    try:
        return create_provider(provider, model)
    except (NVIDIAProviderError, ImportError, ValueError) as exc:
        raise click.ClickException(str(exc)) from None


def _remote_settings(provider, memory_path, no_learn=False):
    if provider == "nvidia":
        # Existing local memory/profile may contain private information.
        # The cloud mode operates on a fresh ephemeral conversation instead.
        return False, True
    return memory_path, no_learn


def _show_setup(report):
    for c in report["checks"]:
        click.echo(f"[{'OK' if c['ok'] else 'FIX'}] {c['name']}: {c['detail']}")
    click.echo("Ready." if report["ok"] else "Setup needs attention.")


@cli.command()
@click.option("--provider", type=click.Choice(["ollama", "nvidia"]), default="ollama", show_default=True)
@click.option("--model", default=None)
@click.option("--ui", is_flag=True, help="Also check phone/web interface dependencies.")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output.")
def doctor(provider, model, ui, as_json):
    """Check configuration without downloading models or sending prompts."""
    from .diagnostics import check_setup
    report = check_setup(provider, model, ui)
    if as_json:
        import json
        click.echo(json.dumps(report))
    else:
        _show_setup(report)
    if not report["ok"]:
        raise click.exceptions.Exit(1)


@cli.command()
@click.option("--provider", type=click.Choice(["ollama", "nvidia"]), default="ollama", show_default=True)
@click.option("--model", default=None)
@click.option("--lan", is_flag=True, help="Allow phone access on trusted private Wi-Fi (password required).")
@click.option("--port", type=click.IntRange(1, 65535), default=7860, show_default=True)
@click.option("--core-port", type=click.IntRange(1, 65535), default=7861, show_default=True)
@click.option("--open", "open_browser", is_flag=True, help="Open your laptop browser.")
@click.option("--browser", "enable_browser", is_flag=True, help="Enable the local-only Chromium browser lab.")
def start(provider, model, lan, port, core_port, open_browser, enable_browser):
    """Launch the core and web UI together; Ctrl+C stops both."""
    from .diagnostics import check_setup
    if enable_browser and (lan or provider != "ollama"):
        raise click.ClickException("Browser Lab requires local Ollama and loopback UI; omit --lan and --provider nvidia.")
    if port == core_port:
        raise click.ClickException("The frontend and core need different ports.")
    report = check_setup(provider, model, ui=True)
    if not report["ok"]:
        _show_setup(report)
        raise click.ClickException("Fix these setup checks, then run byteflow start again.")
    from byteflow_frontend.server import start_server
    try:
        start_server(host="0.0.0.0" if lan else "127.0.0.1", port=port,
                     core_url=f"http://127.0.0.1:{core_port}", open_browser=open_browser,
                     with_core=True, model=model, provider=provider, enable_browser=enable_browser)
    except (ValueError, RuntimeError, OSError) as exc:
        raise click.ClickException(str(exc)) from None


@cli.command()
@click.argument("url")
@click.option("--goal", default=None, help="Ask local Ollama to propose one next step at a time.")
@click.option("--model", default=None, help="Local Ollama model for proposals.")
@click.option("--headless", is_flag=True, help="Run without a visible browser window.")
@click.option("--channel", type=click.Choice(["chrome", "msedge"]), default=None)
@click.option("--allow-origin", multiple=True, help="Additional exact HTTP(S) origin, for example a CDN.")
def browse(url, goal, model, headless, channel, allow_origin):
    """Open an isolated browser and review every AI/manual action."""
    import asyncio, json
    from .browser_control import BrowserSession, BrowserControlError, local_planner
    from .diagnostics import probe_ollama_models
    async def session():
        browser=BrowserSession(headless=headless,channel=channel)
        try:
            state=await browser.open(url,allow_origin)
            provider=None
            if goal:
                # Verify the model endpoint is local before transmitting page text.
                probe_ollama_models()
                provider=_select_provider("ollama",model)
            for _ in range(100):
                click.echo(json.dumps(state,ensure_ascii=False,indent=2))
                if goal:
                    try:
                        proposed=await asyncio.to_thread(local_planner,provider,goal,state)
                    except BrowserControlError as exc:
                        click.echo(str(exc)); proposed=None
                    if proposed:
                        click.echo("Proposed: "+json.dumps(proposed,ensure_ascii=False))
                        if click.confirm("Approve this exact step?",default=False):
                            state=await browser.perform(proposed,state["revision"])
                            if state.get("done"): click.echo(state["answer"]); return
                            continue
                command=click.prompt('Action JSON, "snapshot", or "quit"',default="quit")
                if command=="quit": return
                if command=="snapshot": state=await browser.snapshot(); continue
                try:
                    raw=json.loads(command)
                    from .browser_control import validate_action
                    action=validate_action(raw)
                    click.echo("Proposed: "+json.dumps(action,ensure_ascii=False))
                    if click.confirm("Approve this exact step?",default=False):
                        state=await browser.perform(action,state["revision"])
                        if state.get("done"): click.echo(state["answer"]); return
                except (ValueError,BrowserControlError) as exc:
                    click.echo(f"Not executed: {exc}")
        finally:
            await browser.close()
    try:
        asyncio.run(session())
    except (BrowserControlError,OllamaProviderError,ValueError,OSError) as exc:
        raise click.ClickException(str(exc)) from None


@cli.group()
def task():
    """Create, run, resume and inspect persistent local browser tasks."""


@task.command("create")
@click.argument("url")
@click.argument("goal")
@click.option("--expect", default=None, help="Exact visible page text to verify.")
@click.option("--read-only", is_flag=True, help="Only observed same-origin links, back and scroll; GET/HEAD network requests only.")
@click.option("--max-steps", type=click.IntRange(1,40), default=16, show_default=True)
@click.option("--db", type=click.Path(), default=None, help="Task database path.")
def task_create(url,goal,expect,read_only,max_steps,db):
    """Save a task. Do not include secrets in goal or expected text."""
    import json
    from .task_agent import TaskStore,TaskError,DEFAULT_DB
    from .browser_control import BrowserControlError
    try:
        result=TaskStore(db or DEFAULT_DB).create(goal,url,expect,read_only,max_steps)
        click.echo(json.dumps(result,ensure_ascii=False,indent=2))
    except (TaskError,BrowserControlError,OSError) as exc:
        raise click.ClickException(str(exc)) from None


@task.command("run")
@click.argument("task_id")
@click.option("--provider", type=click.Choice(["ollama","openai","nvidia","gemini","anthropic","compatible"]),default="ollama",show_default=True)
@click.option("--model",default=None)
@click.option("--api-base",default=None,help="Custom compatible API base URL; never put a key here.")
@click.option("--allow-remote-content",is_flag=True,help="Explicitly send the task goal and public-page text to the selected API.")
@click.option("--headless",is_flag=True)
@click.option("--channel",type=click.Choice(["chrome","msedge"]),default=None)
@click.option("--db",type=click.Path(),default=None)
def task_run(task_id,provider,model,api_base,allow_remote_content,headless,channel,db):
    """Start or resume, with a fresh browser context and no replay."""
    import asyncio,json
    from .task_agent import TaskStore,TaskError,DEFAULT_DB,run_task,public_task_url
    from .browser_control import BrowserSession
    from .providers.automation_model import AutomationModel,AutomationModelError
    try:
        store=TaskStore(db or DEFAULT_DB)
        info=store.get(task_id)
        if provider!="ollama" and not info["readonly"]:
            raise TaskError("Remote automation is restricted to explicitly read-only public browsing tasks.")
        if provider!="ollama" and not public_task_url(info["url"]):
            raise TaskError("Remote models cannot receive explicit private-network or local test site content.")
        if provider!="ollama" and not allow_remote_content:
            raise TaskError("Remote models receive public-page text and your goal. Pass --allow-remote-content only if you consent.")
        brain=AutomationModel(provider,model,base_url=api_base,allow_remote=allow_remote_content).prepare()
        browser=BrowserSession(headless=headless,channel=channel,read_only=bool(info["readonly"]))
        def approve(action,snapshot):
            click.echo("Current page: "+snapshot["url"])
            return click.confirm("Approve this exact step?",default=False)
        state,answer=asyncio.run(run_task(store,task_id,brain,browser,approve,click.echo))
        click.echo(json.dumps(state,ensure_ascii=False,indent=2))
        if answer: click.echo("Model answer (requires review): "+answer)
    except (TaskError,AutomationModelError,ValueError,OSError) as exc:
        raise click.ClickException(str(exc)) from None


@cli.group("schedule")
def schedule():
    """Manage bounded local read-only browser checks. No background service is installed."""
    pass


@schedule.command("create")
@click.argument("url")
@click.argument("goal")
@click.option("--expect",required=True,help="Exact expected visible text.")
@click.option("--model",required=True,help="An installed local Ollama model.")
@click.option("--every",type=click.IntRange(300,604800),default=3600,show_default=True,help="Seconds between checks.")
@click.option("--max-runs",type=click.IntRange(1,100),default=12,show_default=True)
@click.option("--max-steps",type=click.IntRange(1,40),default=16,show_default=True)
@click.option("--keep-checking",is_flag=True,help="Continue even after the expected text is observed.")
@click.option("--db",type=click.Path(),default=None)
def schedule_create(url,goal,expect,model,every,max_runs,max_steps,keep_checking,db):
    import json
    from .task_agent import TaskStore,TaskError,DEFAULT_DB
    from .task_schedules import ScheduleStore
    from .browser_control import BrowserControlError
    from .providers.automation_model import AutomationModelError
    try:
        row=ScheduleStore(TaskStore(db or DEFAULT_DB)).create(url,goal,expect,model,every,max_runs,max_steps,not keep_checking)
        click.echo(json.dumps(row,ensure_ascii=False,indent=2))
    except (TaskError,BrowserControlError,AutomationModelError,OSError) as exc:
        raise click.ClickException(str(exc)) from None


@schedule.command("list")
@click.option("--db",type=click.Path(),default=None)
def schedule_list(db):
    import json
    from .task_agent import TaskStore,DEFAULT_DB
    from .task_schedules import ScheduleStore
    click.echo(json.dumps(ScheduleStore(TaskStore(db or DEFAULT_DB)).list(),ensure_ascii=False,indent=2))


@schedule.command("tick")
@click.option("--channel",type=click.Choice(["chrome","msedge"]),default=None)
@click.option("--db",type=click.Path(),default=None)
def schedule_tick(channel,db):
    """Run at most one due schedule now; suitable for a local OS scheduler."""
    import asyncio,json
    from .task_agent import TaskStore,TaskError,DEFAULT_DB,run_task
    from .task_schedules import ScheduleStore,run_one_due,LazyLocalPlanner
    from .browser_control import BrowserSession
    tasks=TaskStore(db or DEFAULT_DB)
    async def runner(row,tid):
        brain=LazyLocalPlanner(row["model"])
        browser=BrowserSession(headless=True,channel=channel,read_only=True)
        await run_task(tasks,tid,brain,browser,lambda *_:False)
    try:
        result=asyncio.run(run_one_due(ScheduleStore(tasks),runner))
        click.echo(json.dumps(result,ensure_ascii=False,indent=2) if result else "No due checks.")
    except (TaskError,OSError) as exc:
        raise click.ClickException(str(exc)) from None


@schedule.command("pause")
@click.argument("schedule_id")
@click.option("--db",type=click.Path(),default=None)
def schedule_pause(schedule_id,db):
    _schedule_state(schedule_id,db,"pause")


@schedule.command("resume")
@click.argument("schedule_id")
@click.option("--db",type=click.Path(),default=None)
def schedule_resume(schedule_id,db):
    _schedule_state(schedule_id,db,"resume")


@schedule.command("recover")
@click.argument("schedule_id")
@click.option("--db",type=click.Path(),default=None)
def schedule_recover(schedule_id,db):
    """Recover only after confirming the previous process has stopped."""
    if not click.confirm("Confirm the prior scheduler process has stopped?",default=False):return
    _schedule_state(schedule_id,db,"recover")


def _schedule_state(schedule_id,db,action):
    from .task_agent import TaskStore,TaskError,DEFAULT_DB
    from .task_schedules import ScheduleStore
    try:click.echo(getattr(ScheduleStore(TaskStore(db or DEFAULT_DB)),action)(schedule_id)["status"])
    except (TaskError,OSError) as exc:raise click.ClickException(str(exc)) from None


@task.command("list")
@click.option("--db",type=click.Path(),default=None)
def task_list(db):
    import json
    from .task_agent import TaskStore,DEFAULT_DB
    click.echo(json.dumps(TaskStore(db or DEFAULT_DB).list(),ensure_ascii=False,indent=2))


@task.command("show")
@click.argument("task_id")
@click.option("--db",type=click.Path(),default=None)
def task_show(task_id,db):
    import json
    from .task_agent import TaskStore,TaskError,DEFAULT_DB
    try: click.echo(json.dumps(TaskStore(db or DEFAULT_DB).get(task_id),ensure_ascii=False,indent=2))
    except TaskError as exc: raise click.ClickException(str(exc)) from None


@task.command("recover")
@click.argument("task_id")
@click.option("--db",type=click.Path(),default=None)
def task_recover(task_id,db):
    from .task_agent import TaskStore,TaskError,DEFAULT_DB
    if not click.confirm("Confirm previous process stopped and its last action was checked?",default=False): return
    try: click.echo(TaskStore(db or DEFAULT_DB).recover(task_id)["note"])
    except TaskError as exc: raise click.ClickException(str(exc)) from None


@task.command("cancel")
@click.argument("task_id")
@click.option("--db",type=click.Path(),default=None)
def task_cancel(task_id,db):
    from .task_agent import TaskStore,TaskError,DEFAULT_DB
    try: click.echo(TaskStore(db or DEFAULT_DB).cancel(task_id)["status"])
    except TaskError as exc: raise click.ClickException(str(exc)) from None


@cli.group()
def workspace():
    """Local-only project research and reviewed draft automation."""


@workspace.command("create")
@click.argument("root",type=click.Path(exists=True,file_okay=False))
@click.argument("goal")
@click.option("--output",required=True,help="New .md or .txt path relative to the chosen folder.")
@click.option("--max-steps",type=click.IntRange(1,40),default=16)
@click.option("--db",type=click.Path(),default=None)
def workspace_create(root,goal,output,max_steps,db):
    import json
    from .task_agent import TaskStore,TaskError,DEFAULT_DB
    from .workspace_tools import WorkspaceError
    try:click.echo(json.dumps(TaskStore(db or DEFAULT_DB).create_workspace(goal,root,output,max_steps),indent=2))
    except (TaskError,WorkspaceError,OSError) as exc:raise click.ClickException(str(exc)) from None


@workspace.command("run")
@click.argument("task_id")
@click.option("--model",default=None)
@click.option("--db",type=click.Path(),default=None)
def workspace_run(task_id,model,db):
    import asyncio,json
    from .task_agent import TaskStore,TaskError,DEFAULT_DB
    from .workspace_agent import run_workspace
    from .providers.automation_model import AutomationModel,AutomationModelError
    try:
        store=TaskStore(db or DEFAULT_DB)
        provider=AutomationModel("ollama",model).prepare()
        def confirm(proposal,scope):
            click.echo("Draft destination: "+str(scope.output))
            click.echo(proposal["text"])
            return click.confirm("Create this exact new draft?",default=False)
        state,answer=asyncio.run(run_workspace(store,task_id,provider,confirm,click.echo))
        click.echo(json.dumps(state,indent=2))
        if answer:click.echo("Model answer (requires review): "+answer)
    except (TaskError,AutomationModelError,OSError) as exc:raise click.ClickException(str(exc)) from None


@cli.command()
@click.argument("request")
@click.option("--provider", type=click.Choice(["ollama", "nvidia"]), default="ollama", show_default=True)
@click.option("--model", default=None, help="Model name; Ollama defaults to llama3, NVIDIA uses NVIDIA_MODEL.")
@click.option(
    "--memory-path",
    default=DEFAULT_MEMORY_PATH,
    help="Path to persistent memory JSON file. Use 'none' to disable persistence.",
)
@click.option(
    "--execute/--no-execute",
    default=None,
    help="Run generated code (local Ollama only); defaults on for Ollama.",
)
@click.option("--timeout", default=10, help="Execution timeout in seconds.")
@click.option(
    "--no-learn",
    is_flag=True,
    help="Don't extract durable facts from this exchange into the profile.",
)
def code(request, model, provider, memory_path, execute, timeout, no_learn):
    """Coding mode: generate (and by default run) Python code for a request."""
    memory_path = None if memory_path.lower() == "none" else memory_path
    if memory_path:
        _ensure_memory_dir(memory_path)

    memory_path, no_learn = _remote_settings(provider, memory_path, no_learn)
    if provider == "nvidia" and execute:
        raise click.ClickException("Execution of NVIDIA-generated code is disabled; use local Ollama.")
    agent = Agent(provider=_select_provider(provider, model), memory_path=memory_path, learn=not no_learn)

    try:
        result = agent.code(request, execute=(provider == "ollama" if execute is None else execute), timeout=timeout)
    except (NVIDIAProviderError, OllamaProviderError) as exc:
        raise click.ClickException(str(exc)) from None

    click.echo("=== CODE ===")
    click.echo(result["code"])

    if result["executed"]:
        click.echo("")
        click.echo("=== EXECUTION ===")
        click.echo(result["result"].format())
        if not result["result"].success:
            click.echo("")
            click.echo("(The code ran but did not finish successfully - see errors above.)")


@cli.command()
@click.argument("prompt")
@click.option("--provider", type=click.Choice(["ollama", "nvidia"]), default="ollama", show_default=True)
@click.option("--model", default=None, help="Model name; Ollama defaults to llama3, NVIDIA uses NVIDIA_MODEL.")
@click.option(
    "--memory-path",
    default=DEFAULT_MEMORY_PATH,
    help="Path to persistent memory JSON file. Use 'none' to disable persistence.",
)
@click.option(
    "--no-builtin-tools",
    is_flag=True,
    help="Don't register the built-in arithmetic tools (add/subtract/multiply/divide).",
)
@click.option(
    "--enable-desktop-tools",
    is_flag=True,
    help="Register desktop helper tools (launch apps/files, list/search folders, "
         "clipboard, organize files). Off by default - these can touch your filesystem.",
)
@click.option(
    "--no-extensions",
    is_flag=True,
    help="Don't auto-load extensions from byteflow/extensions/ (see extension_loader.py).",
)
@click.option(
    "--extension-path",
    multiple=True,
    help="Also load an extension from this folder, even if it's outside "
         "byteflow/extensions/ (e.g. a sibling project like DataLab). "
         "Repeatable: --extension-path X --extension-path Y",
)
def run(prompt, model, provider, memory_path, no_builtin_tools, enable_desktop_tools, no_extensions, extension_path):
    """Run the ByteFlow agent (planner + tools, falls back to chat)."""
    memory_path = None if memory_path.lower() == "none" else memory_path
    if memory_path:
        _ensure_memory_dir(memory_path)

    memory_path, no_learn = _remote_settings(provider, memory_path)
    agent = Agent(provider=_select_provider(provider, model), memory_path=memory_path, learn=not no_learn)
    if not no_builtin_tools:
        register_builtin_tools(agent)
    if provider == "nvidia" and (enable_desktop_tools or extension_path):
        raise click.ClickException("Desktop tools and external extensions require local Ollama.")
    if enable_desktop_tools:
        register_desktop_tools(agent)
    if provider == "ollama" and (not no_extensions or extension_path):
        _load_extensions(agent, skip_default=no_extensions, extra_paths=extension_path)

    try:
        result = agent.run(prompt) if provider == "ollama" else agent.chat(prompt)
    except (NVIDIAProviderError, OllamaProviderError) as exc:
        raise click.ClickException(str(exc)) from None

    if isinstance(result, dict) and "code" in result:
        # run() routed this to code mode
        click.echo("=== CODE ===")
        click.echo(result["code"])
        if result["executed"]:
            click.echo("")
            click.echo("=== EXECUTION ===")
            click.echo(result["result"].format())
            if not result["result"].success:
                click.echo("")
                click.echo("(The code ran but did not finish successfully - see errors above.)")
    else:
        click.echo("=== OUTPUT ===")
        click.echo(str(result))


@cli.command()
@click.argument("message")
@click.option("--provider", type=click.Choice(["ollama", "nvidia"]), default="ollama", show_default=True)
@click.option("--model", default=None, help="Model name; Ollama defaults to llama3, NVIDIA uses NVIDIA_MODEL.")
@click.option(
    "--memory-path",
    default=DEFAULT_MEMORY_PATH,
    help="Path to persistent memory JSON file. Use 'none' to disable persistence.",
)
@click.option(
    "--no-personality",
    is_flag=True,
    help="Disable the default mentor/companion personality (neutral assistant instead).",
)
@click.option(
    "--no-learn",
    is_flag=True,
    help="Don't extract durable facts from this conversation into the profile.",
)
def chat(message, model, provider, memory_path, no_personality, no_learn):
    """Chat directly with the agent (general Q&A, code help, explanations)."""
    memory_path = None if memory_path.lower() == "none" else memory_path
    if memory_path:
        _ensure_memory_dir(memory_path)

    memory_path, no_learn = _remote_settings(provider, memory_path, no_learn)
    agent = Agent(provider=_select_provider(provider, model), memory_path=memory_path, learn=not no_learn)
    if no_personality:
        agent.personality = None

    try:
        response = agent.chat(message)
    except (NVIDIAProviderError, OllamaProviderError) as exc:
        raise click.ClickException(str(exc)) from None

    click.echo(response)


@cli.command()
@click.option(
    "--memory-path",
    default=DEFAULT_MEMORY_PATH,
    help="Path to persistent memory JSON file (used to derive the default profile path).",
)
@click.option(
    "--profile-path",
    default=None,
    help="Path to profile JSON file directly. Overrides --memory-path derivation.",
)
@click.option("--clear", is_flag=True, help="Clear the stored profile (forget everything learned).")
@click.option("--forget", default=None, help="Remove a specific fact (exact or close text match).")
def profile(memory_path, profile_path, clear, forget):
    """Inspect, clear, or edit ByteFlow's learned profile (durable facts about you)."""
    from .profile import Profile

    if profile_path is None:
        base, ext = memory_path.rsplit(".", 1) if "." in memory_path else (memory_path, "json")
        profile_path = f"{base}_profile.{ext}"

    prof = Profile(path=profile_path)

    if clear:
        prof.clear()
        click.echo(f"Cleared profile at {profile_path}")
        return

    if forget:
        removed = prof.remove_fact(forget)
        click.echo("Removed." if removed else "No matching fact found.")
        return

    click.echo(prof.format())


@cli.command()
@click.option(
    "--memory-path",
    default=DEFAULT_MEMORY_PATH,
    help="Path to persistent memory JSON file.",
)
@click.option("--clear", is_flag=True, help="Clear stored memory.")
@click.option("--n", type=click.IntRange(0, 1000), default=10, help="Number of recent entries to show.")
@click.option(
    "--search",
    default=None,
    help="Semantically search memory for entries relevant to this text, "
         "instead of showing the most recent ones.",
)
def memory(memory_path, clear, n, search):
    """Inspect, search, or clear ByteFlow's persistent memory."""
    from .memory import Memory

    mem = Memory(path=memory_path)

    if clear:
        if not mem.clear():
            raise click.ClickException("Memory could not be cleared on disk.")
        click.echo(f"Cleared memory at {memory_path}")
        return

    if search:
        results = mem.search(search, top_k=n)
        if not results:
            click.echo("(no relevant memory found)")
            return
        for entry, score in results:
            click.echo(f"[{score:.3f}] [{entry.get('timestamp', '?')}] {entry['role']}: {entry['content']}")
        return

    entries = mem.get_recent(n)
    if not entries:
        click.echo("(no memory stored yet)")
        return

    for e in entries:
        click.echo(f"[{e.get('timestamp', '?')}] {e['role']}: {e['content']}")


@cli.command()
@click.argument("model_name")
@click.option("--base-model", default="llama3", help="Existing Ollama model to build on.")
@click.option(
    "--memory-path",
    default=DEFAULT_MEMORY_PATH,
    help="Path to memory JSON file (used to derive the default profile path).",
)
@click.option(
    "--profile-path",
    default=None,
    help="Path to profile JSON file directly. Overrides --memory-path derivation.",
)
@click.option(
    "--no-personality",
    is_flag=True,
    help="Don't bake in the default mentor/companion personality.",
)
@click.option(
    "--instructions",
    default=None,
    help="Extra free-text instructions to bake into the model's system prompt.",
)
def tune(model_name, base_model, memory_path, profile_path, no_personality, instructions):
    """
    Bake your learned profile facts and personality into a real, new,
    named local Ollama model (deliberate, manual - run this yourself
    when you want to, not automatically).

    This does NOT change the base model's weights - it creates a new
    Ollama model (via `ollama create`) that wraps the base model with a
    permanent system prompt containing what ByteFlow has learned about
    you. Afterwards you can run it directly with `ollama run <model_name>`,
    or point ByteFlow's --model option at it.

    Requires the `ollama` CLI to be installed and on your PATH.
    """
    from .tune import create_tuned_model, TuneError, ollama_available
    from .profile import Profile

    if not ollama_available():
        click.echo(
            "Error: the 'ollama' command was not found on your PATH.\n"
            "Install Ollama (https://ollama.com) to use this command."
        )
        raise SystemExit(1)

    if profile_path is None:
        base, ext = memory_path.rsplit(".", 1) if "." in memory_path else (memory_path, "json")
        profile_path = f"{base}_profile.{ext}"

    prof = Profile(path=profile_path)
    facts = prof.all_facts()

    if not facts:
        click.echo(
            f"No learned facts found at {profile_path}.\n"
            "Chat with ByteFlow a bit first (facts are extracted automatically), "
            "or pass --profile-path to point at a different profile."
        )
        raise SystemExit(1)

    personality = None if no_personality else DEFAULT_PERSONALITY

    click.echo(f"Building '{model_name}' from base model '{base_model}' with {len(facts)} learned fact(s)...")

    try:
        modelfile_path = create_tuned_model(
            model_name=model_name,
            base_model=base_model,
            profile_facts=facts,
            personality=personality,
            extra_instructions=instructions,
        )
    except TuneError as e:
        click.echo(f"Error: {e}")
        raise SystemExit(1)

    click.echo(f"Done. Modelfile written to {modelfile_path}")
    click.echo(f"Model '{model_name}' created. Try it with: ollama run {model_name}")


@cli.command()
@click.argument("topic")
@click.option(
    "--platform",
    default="linkedin",
    help="Target platform (linkedin, twitter, x, facebook). Determines the URL opened.",
)
@click.option("--tone", default=None, help="Optional tone guidance, e.g. 'excited', 'professional', 'casual'.")
@click.option("--model", default="llama3", help="Ollama model name to use.")
@click.option(
    "--no-open",
    is_flag=True,
    help="Just draft and copy to clipboard - don't open the platform site.",
)
def post(topic, platform, tone, model, no_open):
    """
    Draft a social media post and stage it for you to publish yourself.

    This NEVER posts automatically. It drafts text with the LLM, copies
    it to your clipboard, and opens the platform's compose page - you
    paste, review, and click Post yourself. There is no browser
    automation and no auto-publishing, by design.
    """
    agent = Agent(provider=OllamaProvider(model=model), memory_path=None)

    result = agent.draft_social_post(topic, platform=platform, tone=tone, open_site=not no_open)

    if result["draft"] is None:
        click.echo(f"Error: {result['warning']}")
        raise SystemExit(1)

    click.echo("=== DRAFT ===")
    click.echo(result["draft"])
    click.echo("")

    if result["clipboard"]:
        click.echo("Copied to clipboard.")
    else:
        click.echo("Could NOT copy to clipboard - is 'pyperclip' installed? Run: pip install pyperclip")
        click.echo("(Or: pip install byteflow[clipboard])")
        click.echo("Copy the draft text above manually instead.")

    click.echo("")

    if not no_open:
        if result["launched"]:
            click.echo(f"Opened {platform} in your browser.")
            click.echo("ByteFlow does NOT type or paste anything for you - that's a deliberate safety choice.")
            click.echo("Next steps:")
            click.echo("  1. Click into the post text box on the page that just opened")
            click.echo("  2. Press Ctrl+V to paste (the draft is on your clipboard)")
            click.echo("  3. Review it, then click Post yourself")
        elif result["platform_url"]:
            click.echo(f"Could not open the browser automatically. Go to: {result['platform_url']}")
            click.echo("Then click into the post box, paste (Ctrl+V), review, and post.")
        else:
            click.echo(f"Unknown platform '{platform}' - no URL to open. Supported: linkedin, twitter, x, facebook.")


@cli.command(name="open")
@click.argument("target", required=False)
@click.option("--list", "show_list", is_flag=True, help="List all known shortcut names instead of opening anything.")
def open_(target, show_list):
    """
    Open an app, file, URL, or shortcut directly - no LLM call needed.

    \b
    TARGET can be:
      - a shortcut name, e.g. youtube, spotify, gmail, vscode, calculator
      - a raw URL, e.g. https://example.com
      - a file path
      - an app name your OS already knows, e.g. notepad

    \b
    Examples:
      byteflow open youtube
      byteflow open https://example.com
      byteflow open C:\\Users\\me\\Documents\\notes.txt
      byteflow open --list
    """
    if show_list:
        click.echo("Known shortcuts:")
        for name in list_shortcuts():
            click.echo(f"  {name}")
        return

    if not target:
        click.echo("Usage: byteflow open <target>")
        click.echo("Run 'byteflow open --list' to see known shortcut names.")
        return

    click.echo(launch(target))


@cli.command()
@click.option("--model", default="llama3", help="Ollama model name to use.")
@click.option(
    "--memory-path",
    default=DEFAULT_MEMORY_PATH,
    help="Path to persistent memory JSON file. Use 'none' to disable persistence.",
)
@click.option(
    "--no-desktop-tools",
    is_flag=True,
    help="Don't register desktop helper tools (launch/files/clipboard/organize) on the companion's agent.",
)
@click.option(
    "--voice-input",
    is_flag=True,
    help="Add a push-to-talk microphone button (requires 'vosk'+'sounddevice' and a downloaded model).",
)
@click.option(
    "--voice-output",
    is_flag=True,
    help="Speak replies aloud using your OS's built-in voice (requires 'pyttsx3').",
)
@click.option(
    "--voice",
    is_flag=True,
    help="Shortcut for --voice-input --voice-output.",
)
@click.option(
    "--conversation-mode",
    is_flag=True,
    help="Hands-free continuous listening - auto-detects when you start/stop talking, "
         "no clicking per utterance (requires 'vosk'+'sounddevice' and a downloaded model).",
)
@click.option(
    "--no-extensions",
    is_flag=True,
    help="Don't auto-load extensions from byteflow/extensions/ (see extension_loader.py).",
)
@click.option(
    "--extension-path",
    multiple=True,
    help="Also load an extension from this folder (e.g. a sibling project like DataLab). "
         "Repeatable: --extension-path X --extension-path Y",
)
@click.option("--safe-chat/--legacy-tools",default=True,help="Default unified chat with reviewed actions; opt into legacy tools if needed.")
@click.option("--provider",type=click.Choice(["ollama","openai","nvidia","gemini","anthropic","compatible"]),default="ollama")
@click.option("--api-base",default=None)
@click.option("--allow-remote-content",is_flag=True,help="Explicitly send the current conversation turns to the selected API; no local memory is included.")
@click.option("--personal-profile",type=click.Path(exists=True,dir_okay=False,path_type=str),default=None,help="Opt in to a private local JSON profile for verified Ollama plain chat only.")
def companion(model, memory_path, no_desktop_tools, voice_input, voice_output, voice, conversation_mode,
              no_extensions, extension_path,safe_chat,provider,api_base,allow_remote_content,personal_profile):
    """
    Launch the ByteFlow desktop companion - a small always-on-top robot
    character. Click it to open a chat panel, drag it to move it, or
    right-click to quit. Blocks until you close it.

    The default unified chat handles conversation and scoped research tasks
    with explicit approval. Use --legacy-tools for the older agent workflow.

    Requires tkinter (ships with Python on Windows/macOS; on Linux you
    may need: sudo apt install python3-tk). Voice features are optional
    and degrade gracefully (with a printed notice, never a crash) if
    their libraries/model aren't installed - see --voice-input/--voice-output.
    """
    try:
        import tkinter  # noqa: F401 - just checking availability
    except ImportError:
        click.echo(
            "Error: tkinter is not available in this Python installation.\n"
            "On Windows/macOS it ships with the standard installer - try reinstalling Python.\n"
            "On Linux: sudo apt install python3-tk"
        )
        raise SystemExit(1)

    if safe_chat:
        from types import SimpleNamespace
        from .conversation import Conversation, CompanionRoute, local_task_runner, launch_embedded_browser, schedule_store, public_search, prepare_chat_model
        from .providers.automation_model import AutomationModel, AutomationModelError
        from .task_agent import TaskStore
        from .model_registry import resolve_model
        from .companion import run_companion
        if provider != "ollama" and not allow_remote_content:
            raise click.ClickException("Remote conversation requires --allow-remote-content. The current bounded conversation will be sent to that provider.")
        try:
            selected = resolve_model(model) if provider == "ollama" else model
            if provider != "ollama" and model == "llama3":
                selected = None
            dialogue = AutomationModel(provider,selected,base_url=api_base,allow_remote=allow_remote_content).prepare()
        except AutomationModelError as exc:
            raise click.ClickException(str(exc)) from None
        from pathlib import Path
        from .saved_memory import SavedMemoryStore
        from .connectors import public_repository_evidence
        from .web_research import research
        if personal_profile:
            from .private_personalization import load_personal_profile
            try:
                load_personal_profile(personal_profile)
            except (ValueError,OSError):
                raise click.ClickException("Private profile is invalid or unreadable.") from None
        from .coding_workflow import CodingJournal
        route=CompanionRoute(Conversation(dialogue,personalization_path=personal_profile),TaskStore,runner=local_task_runner(dialogue,TaskStore),
                             browser_launcher=launch_embedded_browser,schedule_factory=lambda:schedule_store(TaskStore),
                             searcher=public_search,memory_factory=lambda:SavedMemoryStore(Path.home()/".byteflow"/"saved_memory.sqlite3"),
                             repository_reader=public_repository_evidence,researcher=research,model_factory=prepare_chat_model,journal_factory=CodingJournal)
        run_companion(agent=SimpleNamespace(provider=dialogue),conversation_route=route,
                      voice_input=voice_input or voice,voice_output=voice_output or voice,
                      conversation_mode=conversation_mode)
        return
    if provider != "ollama" or api_base or allow_remote_content or personal_profile:
        raise click.ClickException("Use --safe-chat with provider or private profile options.")

    memory_path = None if memory_path.lower() == "none" else memory_path
    if memory_path:
        _ensure_memory_dir(memory_path)

    # ── Resolve model alias (q1, l3, mb, etc.) ─────────────────────────────
    try:
        from byteflow.model_registry import resolve_model, get_model_info
        resolved = resolve_model(model)
        if resolved != model:
            click.echo(f"[model] alias '{model}' → '{resolved}'")
            model = resolved
        info = get_model_info(model)
        click.echo(f"[model] {info.get('emoji','🤖')} {info.get('label', model)}")
    except ImportError:
        pass

    agent = Agent(provider=OllamaProvider(model=model), memory_path=memory_path)
    register_builtin_tools(agent)
    if not no_desktop_tools:
        register_desktop_tools(agent)

    # ── Wire all automator tasks ────────────────────────────────────────────
    try:
        from byteflow_automator import Automator
        from byteflow.tools import Tool
        auto = Automator()
        for task in auto.registry.all():
            if task.safe:
                agent.register_tool(Tool(task.name, task.func, task.description))
        click.echo(f"[automator] {len(auto.registry)} tasks loaded")
    except ImportError:
        pass

    # ── Wire KB context ────────────────────────────────────────────────────
    try:
        from byteflow.knowledge_base import get_kb
        kb = get_kb()
        if kb._chunks:
            click.echo(f"[kb] {kb.stats()['total_chunks']} chunks available")
    except Exception:
        pass

    if not no_extensions or extension_path:
        _load_extensions(agent, skip_default=no_extensions, extra_paths=extension_path)

    from .companion import run_companion
    run_companion(
        agent=agent,
        voice_input=voice_input or voice,
        voice_output=voice_output or voice,
        conversation_mode=conversation_mode,
    )


@click.group()
def intents():
    """
    Inspect and improve the intent classifier (see intent_classifier.py)
    that helps route messages like "today weathe ahemdabad" or "open
    file D:\\Sem3" correctly even with typos/unusual phrasing.
    """
    pass


@intents.command(name="evaluate")
def intents_evaluate():
    """
    Honest generalization check: train on synthetic/augmented examples
    only, test on the real observed-bug phrases the model never saw
    verbatim, and print accuracy plus precision-when-confident (the
    metric that actually matters, since a low-confidence guess never
    overrides the existing routing - see IntentClassifier.predict_confident).
    """
    from .intent_classifier import evaluate_generalization
    evaluate_generalization(verbose=True)


@intents.command(name="add")
@click.argument("text")
@click.argument("label")
def intents_add(text, label):
    """
    Record a real correction for future retraining, e.g.:

        byteflow intents add "today waether ahemdabad" weather

    This is how the classifier actually improves over time: the next
    process that trains it (agent.py fits one shared classifier per
    process on startup) will automatically include this example
    alongside the bundled dataset - no code changes needed. Label must
    be one of the existing categories (run with no args to see them).
    """
    from .intent_data import LABELS
    from .intent_feedback import add_feedback_example

    try:
        total = add_feedback_example(text, label)
    except ValueError as e:
        click.echo(f"Error: {e}")
        raise SystemExit(1)

    click.echo(f"Saved. {total} feedback example(s) recorded so far.")
    click.echo(f"(Known labels: {', '.join(LABELS)})")


@intents.command(name="list-feedback")
def intents_list_feedback():
    """Show every real correction recorded so far via `byteflow intents add`."""
    from .intent_feedback import load_feedback_examples

    examples = load_feedback_examples()
    if not examples:
        click.echo("No feedback examples recorded yet. Add one with:\n  byteflow intents add \"<text>\" <label>")
        return
    for text, label in examples:
        click.echo(f"[{label}] {text}")
    click.echo(f"\n{len(examples)} total.")


@intents.command(name="clear-feedback")
@click.confirmation_option(prompt="Delete all recorded feedback examples? This won't touch the built-in training data.")
def intents_clear_feedback():
    """Delete all feedback examples added via `byteflow intents add`."""
    from .intent_feedback import clear_feedback
    clear_feedback()
    click.echo("Cleared.")


cli.add_command(intents)


@click.group()
def extensions():
    """
    Inspect ByteFlow's extension system (see extension_loader.py) - any
    folder with a byteflow_plugin.py can be auto-loaded to add tools,
    without editing ByteFlow's own code. See byteflow/extensions/README.md.
    """
    pass


@extensions.command(name="list")
@click.option(
    "--extension-path",
    multiple=True,
    help="Also check this folder, even if it's outside byteflow/extensions/.",
)
def extensions_list(extension_path):
    """
    Show every extension that WOULD be loaded (from byteflow/extensions/
    plus any --extension-path given), without actually loading them -
    a dry run, safe to use even for extensions with heavy/missing
    dependencies since nothing is imported yet.
    """
    from .extension_loader import discover_extension_folders, default_extensions_dir

    folders = discover_extension_folders(default_extensions_dir())
    folders += [os.path.abspath(p) for p in extension_path]

    if not folders:
        click.echo("No extensions found. See byteflow/extensions/README.md to add one.")
        return

    for folder in folders:
        click.echo(folder)
    click.echo(f"\n{len(folders)} extension(s) found (not loaded - use `byteflow run --extension-path ...` "
               f"or load_all_extensions() in code to actually load them).")


@extensions.command(name="check")
@click.option(
    "--extension-path",
    multiple=True,
    help="Also check this folder, even if it's outside byteflow/extensions/.",
)
def extensions_check(extension_path):
    """
    Actually load every discovered extension onto a throwaway agent
    (no memory persisted) and report which succeeded or failed and
    why - the real test of whether an extension works, since `list`
    alone can't catch a missing dependency or a bug in setup().
    """
    agent = Agent(provider=None, memory_path=False)
    reports = _load_extensions(agent, extra_paths=extension_path)
    if not reports:
        click.echo("No extensions found. See byteflow/extensions/README.md to add one.")


cli.add_command(extensions)


if __name__ == "__main__":
    cli()
