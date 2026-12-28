import assert from "node:assert/strict"
import {writingMemory} from "../infrastructure/agent_memory_client.mjs"
const cfg = {origin:process.argv[2], token:process.env.TEST_MEMORY_SESSION, project:"thesis", session:"planning"}
const client = writingMemory(cfg)
assert.throws(() => writingMemory({...cfg,origin:"https://example.invalid"}))
assert.throws(() => client.query({request_id:"x",tool:"forget",question:"删除"}))
assert.throws(() => client.query({request_id:"x",session:"other",question:"查资料"}))
assert.equal((await client.tools()).tools.length,10)
const first = await client.query({request_id:"a",question:"论文证据回查规范",limit:1})
const other = await client.query({request_id:"b",question:"图像识别方法",limit:1})
assert.notEqual(first.candidates[0].id,other.candidates[0].id)
const select = {request_id:"c",question:"展开第一篇",tool:"select",search_sequence:first.sequence,position:1}
const chosen = await client.query(select)
assert.equal(chosen.reference.id, first.candidates[0].id)
assert.equal((await client.query(select)).replay,true)
await client.confirm({...select,request_id:"d",tool:"save",alias:"引文"})
const next = writingMemory({...cfg,session:"draft"})
const recall = await next.query({request_id:"e",tool:"recall",alias:"引文",question:"取回规范"})
assert.equal(recall.excerpt,"论文证据回查规范")
