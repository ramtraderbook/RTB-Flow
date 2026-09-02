"""Fail-closed immutable WU4C scope verifier."""
import base64,hashlib,json,re,stat,sys
from pathlib import Path
EXPECTED="63c8a38fff560ec61849df4db4e3315697aca7131145eeee68e0658f2bc99bc2"
MODE="strategy"
def fail(x):raise SystemExit("FAIL: "+x)
def dig(x):return hashlib.sha256(x).hexdigest()
def can(x):return json.dumps(x,sort_keys=True,separators=(",",":")).encode()
def ln(x):return x.count(b"\n")+bool(x and not x.endswith(b"\n"))
def pairs(x):
 d={}
 for k,v in x:
  if k in d:fail("duplicate JSON key")
  d[k]=v
 return d
def rel(x):
 if not isinstance(x,str) or not x or "\\" in x or "\x00" in x or x.startswith("/") or re.match(r"^[A-Za-z]:",x) or any(y in ("",".","..") for y in x.split("/")):fail("noncanonical component path")
 return Path(*x.split("/"))
def safe(repo,p):
 try:p.relative_to(repo)
 except ValueError:fail("path escapes repository")
 while 1:
  try:s=p.lstat()
  except OSError as e:fail("unreadable path")
  if stat.S_ISLNK(s.st_mode) or getattr(s,"st_file_attributes",0)&0x400:fail("symlink junction or reparse redirect")
  try:p.resolve(strict=True).relative_to(repo.resolve(strict=True))
  except (OSError,ValueError):fail("resolved path escapes repository")
  if p==repo:return
  p=p.parent
def comp(repo,x):
 base={"kind","path","role","sha256","byte_size","physical_line_count"}; kind=x.get("kind") if isinstance(x,dict) else None
 need=base if kind=="whole_file" else base|{"start_anchor","end_anchor","raw_bytes_base64"}
 if kind not in ("whole_file","raw_unique_hunk") or set(x)!=need or not isinstance(x["role"],str) or not x["role"] or not re.fullmatch(r"[0-9a-f]{64}",x["sha256"]):fail("component schema")
 if type(x["byte_size"])!=int or x["byte_size"]<0 or type(x["physical_line_count"])!=int or x["physical_line_count"]<=0:fail("component counts")
 p=repo/rel(x["path"]);safe(repo,p)
 if not p.is_file():fail("component is not regular")
 b=p.read_bytes()
 if kind!="whole_file":
  nl="\r\n" if b"\r\n" in b else "\n";a,z=x["start_anchor"].replace("\n",nl).encode(),x["end_anchor"].replace("\n",nl).encode()
  if not all(isinstance(x[k],str) and x[k] for k in ("start_anchor","end_anchor","raw_bytes_base64")) or b.count(a)!=1 or b.count(z)!=1:fail("raw unique hunk anchors")
  i,j=b.index(a),b.index(z)
  if j<i:fail("raw hunk order")
  b=b[i:j+len(z)]
  try:f=base64.b64decode(x["raw_bytes_base64"],validate=True)
  except (ValueError,TypeError):fail("raw hunk encoding")
  if b!=f:fail("raw hunk bytes")
 if len(b)!=x["byte_size"] or ln(b)!=x["physical_line_count"] or dig(b)!=x["sha256"]:fail("component identity")
 return x["physical_line_count"]
def main(arg):
 script=Path(__file__).absolute();repo=script.parents[3];p=Path(arg).absolute()
 if p.parent!=script.parent:fail("manifest location")
 safe(repo,repo);safe(repo,p)
 try:d=json.loads(p.read_text("utf8"),object_pairs_hook=pairs)
 except Exception as e:fail("manifest unreadable")
 top={"components","historical_baseline","integrity_sha256","overlap","purpose","review_workload","schema_version","work_unit"}|({"operator_evidence_references"} if MODE=="strategy" else set())
 if not isinstance(d,dict) or set(d)!=top:fail("top schema")
 u={k:v for k,v in d.items() if k!="integrity_sha256"}
 if d["integrity_sha256"]!=EXPECTED or d["integrity_sha256"]!=dig(can(u)):fail("immutable document identity")
 if not isinstance(d["components"],list) or not d["components"]:fail("components")
 roles=set();total=0;by={}
 for x in d["components"]:
  if x.get("role") in roles:fail("duplicate role")
  roles.add(x.get("role"));by[x["role"]]=x;total+=comp(repo,x)
 o=d["overlap"]
 if set(o)!={"component","counted_in_runtime_workload","counted_in_strategy_workload","with_work_unit"} or o["counted_in_runtime_workload"] is not True or o["counted_in_strategy_workload"] is not True:fail("overlap schema")
 if MODE=="runtime":
  if d["schema_version"]!=2 or d["work_unit"]!="wu4c-real-bundle-emission-runtime-correction" or o["with_work_unit"]!="wu4c-strategy-scope-attribution" or o["component"]!=by.get("strategy_authority_schema_assertions_overlap"):fail("runtime exact schema")
  q=d["review_workload"];want={"component_lines":total,"manifest_lines":ln(p.read_bytes()),"verifier_lines":ln(script.read_bytes()),"maximum":400,"total_lines":total+ln(p.read_bytes())+ln(script.read_bytes()),"within_maximum":total+ln(p.read_bytes())+ln(script.read_bytes())<=400}
  if q!=want or q["total_lines"]>400:fail("runtime workload")
 else:
  if d["schema_version"]!=3 or d["work_unit"]!="wu4c-strategy-scope-attribution" or o["with_work_unit"]!="wu4c-real-bundle-emission-runtime-correction" or total!=133 or o["component"].get("role")!="strategy_authority_schema_assertions_overlap":fail("strategy exact schema")
  comp(repo,o["component"])
  want={"component_total":133,"maximum":400,"method":"sum(component.physical_line_count); reciprocal overlap is already contained in focused_test","tracked_changed_lines_statement":"Operator evidence references are not tracked changed lines.","within_maximum":True}
  if d["review_workload"]!=want:fail("strategy workload")
 print(f"OK: {d['work_unit']} scope={d['review_workload']} integrity=sha256:{d['integrity_sha256']}")
if __name__=="__main__":
 if len(sys.argv)!=2:fail("usage")
 main(sys.argv[1])
