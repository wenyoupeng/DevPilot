'use strict';
// 检索与知识库术语速查：名词（中文名）｜干了什么（大白话）｜项目里怎么体现。
// 数据与 docs/检索名词速查.md 同步维护。
const GLOSSARY_TERMS=[
 ['Git 仓库（原件库）','大家用 Obsidian 写的笔记真正存放的地方，服务进程碰不到它，碰了怕出安全事故','注册仓库目录；knowledge/storage.py 登记'],
 ['export（搬运工进程）','定时把 Git 原件过滤一遍、全量抄到检索用的书架上；镜像库的唯一写方','knowledge/export.py 的 run()/main()，定时任务驱动'],
 ['镜像库 mirror（公开书架）','检索实际读取的过滤副本目录，每公司一个子目录','/var/lib/devpilot/library/<公司>'],
 ['收件箱 inbox（投稿箱）','MCP 提交只进这个箱子，走「投稿→审稿→搬运」流程，不直接上书架','/var/lib/devpilot/inbox；core.py save() 的落点'],
 ['Tenants/scope（门卫）','按 API Key 算清楚你能看哪几个项目、能不能翻共享知识，产出带权限的检索对象','knowledge/tenants.py scope()'],
 ['Knowledge（安全书架管理员）','安全读写单目录：拦 ../ 穿越、拦符号链接、配额、原子写入','knowledge/core.py Knowledge'],
 ['KB_STATE（台账本）','服务状态目录：检索配置、索引账本、锁、审计日志全在这','/var/lib/devpilot；retrieval.py/vectors.py 读写'],
 ['company_secrets + Fernet（保险柜+锁）','各公司 API Key 加密存储；百炼 Key 复用这条通道','ai/credentials.py；主密钥 /var/lib/devpilot/ai-secrets/master.key（旧部署可保留 /var/lib/kb-ai-secrets）'],
 ['credential_revision（钥匙版本号）','取密钥必须报见过的版本，换 Key 后旧版本失效，防止配置和密钥错位','ai/jobs.py api_key(revision,...)'],
 ['FTS5','SQLite 自带的全文检索，现网在用的老引擎','knowledge/search.py；混合链路异常时的降级兜底'],
 ['BM25（打分公式）','按词排先后：烂大街的词不值钱，稀有词命中值钱；FTS5 和 Milvus 都用它','search.py bm25()；Milvus sparse_* 字段内置'],
 ['单字+bigram 分词','老中文切法：「数据库」切成 数 据 据库——换说法就搜不到','search.py tokens()；R@1=0.276 的病根'],
 ['coverage_floor（字面覆盖率门槛）','命中的有效词占比低于 0.5 就过滤；仅词法模式用，混合模式只加分不过滤','配置 coverage_floor；search.py 过滤 / retrieval.py 加分'],
 ['retrieve()（唯一的门）','MCP、网页、评审搜索共用的入口，换引擎只改它，对外契约不变','knowledge/retrieval.py retrieve()'],
 ['chunking（切大块）','Markdown 切块：剥元数据、带标题链、代码块不切/补全围栏、记行号、短文档整块兜底','knowledge/chunking.py'],
 ['doc_sha（文档指纹）','文档内容 hash：没变不重建索引；命中块指纹过期就丢弃','vectors.py docs/chunks 表与鲜度过滤'],
 ['Milvus Lite（嵌入式向量库）','存向量的本地数据库，一个目录搞定，API 与正式版一致好迁移','vectors.py VectorStore；数据在 KB_STATE/vectors/'],
 ['单进程锁','milvus-lite 同库只准一个进程打开——逼出了「脏标记+进程内索引线程」','spike 实测；export.py 只 touch 标记'],
 ['embedding（向量化）','把文本变成 1024 个数字，意思近数字就近，专治换说法','百炼 text-embedding-v4；vectors.py embed_texts'],
 ['dense 路（语义路）','按向量距离找块，负责同义/口语改写','search_leg(\'dense\',...)'],
 ['sparse_text 路（关键词路）','Jieba 分词的 BM25，词对上就排前','collection sparse_text 字段'],
 ['Jieba（中文切词器）','切成整词：「数据库/连接/失败」；R@1 0.276→0.552 全靠换它','jieba==0.42.1；schema tokenizer 参数'],
 ['sparse_ident 路（标识符路）','专管 hex/API 名：edab83f2 被普通切词切碎，靠这条路救回来','collection ident/sparse_ident 字段；ident_tokens()'],
 ['三路召回','查一次三条路各捞 50 个候选块','_hybrid() 里三次 search_leg'],
 ['RRF（按名次融合）','不看分数只看名次：A 路第 1+B 路第 3，名次换分相加，解决分数量纲不一致','retrieval.py _rrf_merge()；rrf_k=60'],
 ['应用层 RRF（自家融合）','没用引擎内置 RRFRanker——它不说块是哪路捞的，而阈值过滤和调试都要归属','_rrf_merge() 保留 legs 归属'],
 ['rerank（复审打分）','融合前 30 块交给专门模型逐个打「真的相关吗」，抢 R@1 靠它','百炼 gte-rerank-v2；rerank_texts()'],
 ['rerank_min_score（复审及格线）','复审低于此分就扔；负例题拒答靠它','配置 rerank_min_score（默认 0.5，待校准）'],
 ['dense_min_similarity（语义独召下限）','只被语义路捞到且相似度<0.4 的块才扔，宽松过滤','配置 dense_min_similarity；_hybrid 里 only_dense 判断'],
 ['alias（别名/指路牌）','检索访问别名，实体库版本化；重建时建 v2、挪牌子、删 v1，切换零中断','ensure_collection/begin_rebuild/finish_rebuild'],
 ['标量过滤（按标签先筛）','查询带 project=="X" or doc_type=="shared"，没权限的块不进候选','vectors.py filter_expr()'],
 ['SQLite 旁表（索引账本）','记录建了哪些文档、指纹、切不出块的文档，供鲜度过滤与对账','KB_STATE/vectors-meta.sqlite3'],
 ['索引任务队列（待办清单）','export 抄完书架把变化写进 SQLite 任务表；DevPilot 后端里的常驻消费者逐条执行','index_tasks/expected_state；index_worker.py'],
 ['对账 reconcile（查账）','账本清单 vs 库里实际块，缺了补、多了删，防崩溃留烂账','vectors.py reconcile()'],
 ['config_revision（配置版本号）','改检索配置必须报见过的版本，乐观锁防管理员互踩','retrieval.py save_config()'],
 ['降级链（退路）','向量库打不开/百炼欠费→退回 FTS5；复审超时→按融合名次返回；索引线程崩→指纹挡旧块','retrieve() try/except；rerank_state=\'skipped\'']];

function renderGlossary(root){
 const form=el('form','search-row'),input=el('input');input.type='search';input.placeholder='搜索名词或关键词';input.setAttribute('aria-label','搜索名词');form.append(input);form.onsubmit=e=>e.preventDefault();
 const holder=el('div');root.append(form,holder);
 const flow=card('一条查询的路（速记）');
 flow.append(el('p','','retrieve() → 看 mode → 检查向量库 → 看脏标记要不要补索引 → embed 查询 → 三路各捞 50 块 → 指纹过滤 → RRF 合并 → 加分项调整 →（可选）复审打分过滤 → 折叠成文档 → 返回'));
 function draw(){
  const q=input.value.trim().toLowerCase();
  const rows=GLOSSARY_TERMS.filter(r=>!q||r.join(' ').toLowerCase().includes(q))
   .map(r=>[el('strong','',r[0]),r[1],el('code','',r[2])]);
  holder.replaceChildren(table(['名词（中文名）','干了什么','项目里怎么体现'],rows));
 }
 input.oninput=draw;draw();root.append(flow);
}
