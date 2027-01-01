from unittest.mock import Mock
from byteflow.conversation import Conversation,CompanionRoute
from byteflow.saved_memory import SavedMemoryStore
from byteflow.task_agent import TaskStore
from byteflow.connectors import RepositoryEvidence

def test_memory_stays_local_and_voice_mutation_reviewed(tmp_path):
 model=Mock()
 memory=lambda:SavedMemoryStore(tmp_path/'memory.sqlite')
 route=CompanionRoute(Conversation(model),lambda:TaskStore(tmp_path/'tasks.sqlite'),memory_factory=memory)
 assert 'Saved locally' in route.handle('remember language = Hinglish')
 assert 'language: Hinglish' in route.handle('show saved memory')
 card=route.handle('remember project ByteFlow: model = Ollama',spoken=True)
 assert 'Type approve' in str(card)
 assert len(memory().list())==1
 assert 'Type approve' in route.handle('approve',spoken=True)
 assert 'Saved locally' in route.handle('approve',review_token=card.token)
 assert len(memory().list())==2
 assert 'removed' in route.handle('forget memory 1')
 model.dialogue.assert_not_called()

def test_public_repository_needs_explicit_review(tmp_path):
 model=Mock()
 reader=Mock(return_value=RepositoryEvidence('demo/repo','https://github.com/demo/repo','main',False,'https://api.github.com/repos/demo/repo'))
 route=CompanionRoute(Conversation(model),lambda:TaskStore(tmp_path/'tasks.sqlite'),repository_reader=reader)
 card=route.handle('check public GitHub repository demo/repo')
 assert 'no sign-in or changes' in str(card)
 reader.assert_not_called()
 assert 'default branch main' in route.handle('approve',review_token=card.token)
 reader.assert_called_once_with(owner='demo',repository='repo',authorized=True)
 model.dialogue.assert_not_called()

def test_research_sources_require_approval_and_stay_out_of_model(tmp_path):
 model=Mock()
 researcher=Mock(return_value={'status':'partial','opened_source_count':1,'evidence':[{'citation':'[S1]','title':'Example','url':'https://example.com','evidence_status':'opened_public_source','excerpt':'Source proof'}],'limitations':['No claim-level verification']})
 route=CompanionRoute(Conversation(model),lambda:TaskStore(tmp_path/'tasks.sqlite'),researcher=researcher)
 card=route.handle('research the web for Python packaging | Python official documentation')
 assert 'Type approve' in str(card)
 researcher.assert_not_called()
 assert 'Searching' in route.handle('approve',review_token=card.token)
 route._run_thread.join(3)
 assert '[S1]' in (result:=route.poll()) and 'Source proof' in result and 'partial' in result
 researcher.assert_called_once_with('Python packaging',followup_queries=['Python official documentation'],allow_source_fetch=True)
 model.dialogue.assert_not_called()

def test_private_profile_only_reaches_dedicated_local_plain_chat(tmp_path,monkeypatch):
 from byteflow import private_personalization as pp
 local=Mock(provider='ollama',model='qwen',base='http://127.0.0.1:11434')
 remote=Mock(provider='nvidia',model='some-remote',base='https://example.com')
 remote.dialogue.return_value='remote response'
 adapter=Mock()
 adapter.dialogue.return_value='Hello Aman, context from profile'
 constructor=Mock(return_value=adapter)
 monkeypatch.setattr(pp,'PersonalizedLocalChat',constructor)
 session=Conversation(local,personalization_path=tmp_path/'profile.json')
 session.submit('hello local')
 assert session.wait(2).text=='Hello Aman, context from profile'
 assert constructor.call_args.args[0].enabled
 local.dialogue.assert_not_called()
 session.switch_model(remote)
 assert session.history==[]
 session.submit('hello remote')
 assert session.wait(2).text=='remote response'
 assert remote.dialogue.call_args.args[0]==[{'role':'user','content':'hello remote'}]
 assert constructor.call_count==1
 session.switch_model(local)
 assert session.history==[]
