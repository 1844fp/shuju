"""Local normalized hashed character-ngram vectors. Not semantic embeddings."""
import math,hashlib,json
from datetime import date
from fastapi import HTTPException
from pydantic import BaseModel,Field
from sqlalchemy import Table,Column,String,Text,MetaData,select
import app as core
meta=MetaData();docs=Table('knowledge_vector_document',meta,Column('id',String,primary_key=True),Column('payload',Text))
def vector(text):
    text=''.join(text.lower().split());v=[0]*256
    for n in (1,2,3):
        for i in range(max(0,len(text)-n+1)):
            h=int.from_bytes(hashlib.sha256(text[i:i+n].encode()).digest()[:4],'big');v[h%256]+=1 if h&256 else -1
    length=math.sqrt(sum(x*x for x in v));return [x/length if length else 0 for x in v]
import knowledge_governance as governance
class Document(BaseModel):
    model_config={"extra":"forbid"}
    project_id:governance.Id|None=None
    resource_id:governance.Id|None=None
    title:str=Field(min_length=1,max_length=120)
    version:str=Field(min_length=1,max_length=40)
    effective_date:date
    locator:str=Field(min_length=1,max_length=120)
    text:str=Field(min_length=1,max_length=20000)
def effective_documents(items, as_of=None, version=None):
    """Select whole document revisions before ranking individual chunks."""
    cutoff = (as_of or date.today()).isoformat()
    eligible = [d for d in items if d["effective_date"] <= cutoff]
    if version:
        return [d for d in eligible if d["version"] == version]
    latest = {}
    for doc in eligible:
        if not doc.get("title"):
            continue
        title = doc["title"]
        latest[title] = max(latest.get(title, ""), doc["effective_date"])
    return [d for d in eligible if not d.get("title") or d["effective_date"] == latest[d["title"]]]


def rank_documents(question, items, limit=3, minimum=.15):
    query = vector(question)
    scored = []
    for d in items:
        score = sum(a*b for a,b in zip(query,d["vector"]))
        if score > 0 and score >= minimum:
            scored.append({**{k:v for k,v in d.items() if k!="vector"}, "score":score,
                           "retrieval_method":"local_hashed_character_ngram_cosine"})
    return sorted(scored, key=lambda x:(-x["score"], x["id"]))[:limit]


def install(app):
    @app.post('/api/v1/knowledge/documents',status_code=201)
    def add(body:Document):
        if body.project_id is not None or body.resource_id is not None:
            if not body.project_id or not body.resource_id:raise HTTPException(422,"missing_scope")
            return governance.submit(governance.Candidate(**body.model_dump(),category="source",kind="rag"))
        meta.create_all(core.current_db());value=body.model_dump(mode='json',exclude_none=True);key=hashlib.sha256((body.title+'\0'+body.version).encode()).hexdigest();value.update(id=key,content_sha256=hashlib.sha256(body.text.encode()).hexdigest(),vector=vector(body.text))
        with core.current_db().begin() as c:
            old=c.execute(select(docs.c.payload).where(docs.c.id==key)).scalar()
            if old:
                if json.loads(old)!=value:raise HTTPException(409,'同名同版本已有不同内容，请提升版本')
                return {k:v for k,v in value.items() if k!='vector'}
            if len(c.execute(select(docs.c.id).limit(100)).all())>=100:raise HTTPException(422,'本地知识库最多100个版本文档')
            c.execute(docs.insert().values(id=key,payload=json.dumps(value,ensure_ascii=False)))
        return {k:v for k,v in value.items() if k!='vector'}
    @app.get('/api/v1/knowledge/vector-search')
    def search(q:str,as_of:date|None=None,version:str|None=None,limit:int=5,project_id:governance.Id|None=None):
        if not 1<=len(q)<=2000 or not 1<=limit<=20:raise ValueError('查询长度或条数无效')
        if project_id is not None:
            items=governance.search_docs(project_id)
        else:
            meta.create_all(core.current_db())
            with core.current_db().connect() as c:
                items = [json.loads(x) for x in c.execute(select(docs.c.payload)).scalars()]
        selected = effective_documents(items, as_of, version)
        return {"method":"local_hashed_character_ngram_cosine", "semantic_embeddings":False,
                "matches":governance.recheck(project_id,selected,rank_documents(q, selected, limit, minimum=0))}


def retrieve_documents(question, limit=3):
    meta.create_all(core.current_db())
    with core.current_db().connect() as c:
        items = [json.loads(x) for x in c.execute(select(docs.c.payload)).scalars()]
    return rank_documents(question, effective_documents(items), limit)
