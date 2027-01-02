"""Exact-version retry tests use mock GitHub + local bare Git, never production."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import article_release as ar
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import change_contract_gate as cc


class VersionedPublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.repo = self.dir / "repo"
        self.origin = self.dir / "origin.git"
        subprocess.run(["git","init","--bare","-q",str(self.origin)], check=True)
        subprocess.run(["git","init","-b","main","-q",str(self.repo)], check=True)
        self.git("config","user.email","test@example.invalid")
        self.git("config","user.name","Test")
        self.git("remote","add","origin",str(self.origin))
        (self.repo/"base").write_text("base")
        self.git("add",".");self.git("commit","-qm","base")
        self.base=self.git("rev-parse","HEAD")
        self.git("push","-q","origin","main")
        self.pins=self.dir/"pins"
        self.prs=[]
        self.calls=[]
        self.fail_create=False
        self.fail_create_after=False
        self.fail_close=False
        self.fail_close_before=False
        self.hide_list=False
        self.status="SUCCESS"
        self.real_run=ar._run
        self.addCleanup(patch.stopall)
        patch.object(ar,"_run",side_effect=self.mock_run).start()
        patch.object(ar,"_gh",side_effect=self.gh).start()

    def git(self,*args):
        return subprocess.check_output(["git",*args],cwd=self.repo,text=True).strip()

    def candidate(self,base,html,content="same-approved"):
        self.git("reset","--hard",base)
        for name in ar._version_paths("item"):
            path=self.repo/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps({"category":"dailygoods","content":content}) if "payloads" in name else content)
        article=self.repo/"article/dailygoods/item.html";article.parent.mkdir(parents=True,exist_ok=True);article.write_text(html)
        for name in cc.publication_paths("item","dailygoods",image_format="webp") - set(ar._version_paths("item")) - {"article/dailygoods/item.html"}:
            path=self.repo/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(html)
        self.git("add",".");self.git("commit","-qm","Publish Writer-generated growth article: item")
        return self.git("rev-parse","HEAD")

    def ref(self,branch):
        ref=f"refs/heads/{branch}"
        rows=self.git("ls-remote","--heads","origin",ref).splitlines()
        return rows[0].split()[0] if rows else None

    def mock_run(self,root,*args,check=True):
        self.calls.append(args)
        if args[:2]==("git","push") and args[-1].split(":")[-1].startswith("refs/heads/article-release/"):
            sha,ref=args[-1].split(":")
            previous=self.ref(ref.removeprefix("refs/heads/"))
            base=previous or self.git("merge-base",sha,"origin/main")
            with patch.object(cc,"ROOT",self.repo):
                errors=cc.check(base,sha,destination=ref)
            if errors:
                raise ar.ArticleReleaseError("real pre-push contract denied: "+str(errors))
        if args[:3]==(ar.GH,"pr","close"):
            p=next(p for p in self.prs if str(p["number"])==args[3])
            if self.fail_close_before:
                self.fail_close_before=False
                raise ar.ArticleReleaseError("close not completed")
            p["state"]="CLOSED"
            if self.fail_close:
                self.fail_close=False
                raise ar.ArticleReleaseError("lost close response")
            return SimpleNamespace(stdout="",returncode=0)
        if args[:3]==(ar.GH,"pr","create"):
            if self.fail_create:
                self.fail_create=False
                raise ar.ArticleReleaseError("transient create")
            branch=args[args.index("--head")+1]
            self.prs.append({"number":len(self.prs)+1,"branch":branch,"state":"OPEN","mergeCommit":None,"baseRefName":"main","isCrossRepository":False})
            if self.fail_create_after:
                self.fail_create_after=False
                raise ar.ArticleReleaseError("lost created PR response")
            return SimpleNamespace(stdout="",returncode=0)
        return self.real_run(root,*args,check=check)

    def gh(self,root,*args):
        self.calls.append(args)
        if args[:2]==("pr","list"):
            branch=args[args.index("--head")+1]
            return [] if self.hide_list else [dict(p,headRefName=branch,headRefOid=self.ref(branch)) for p in self.prs if p["branch"]==branch]
        if args[:2]==("pr","view"):
            p=next(p for p in self.prs if p["branch"]==args[2] or str(p["number"])==args[2])
            return dict(p,headRefName=p["branch"],headRefOid=self.ref(p["branch"]),
                        statusCheckRollup=[{"name":"change-contract","conclusion":self.status}])
        if args[:3]==("api","-X","GET"):
            branch=next(x.split(":",1)[1] for x in args if x.startswith("head="))
            return [{"number":p["number"]} for p in self.prs if p["branch"]==branch]
        if args[:3]==("api","-X","POST"):
            return {}
        if args[:3]==("api","-X","PUT"):
            head=next(x.split("=",1)[1] for x in args if x.startswith("sha="))
            subprocess.run(["git","--git-dir",str(self.origin),"update-ref","refs/heads/main",head],check=True)
            self.prs[0].update(state="MERGED",mergeCommit={"oid":head})
            return {"merged":True,"sha":head}
        raise AssertionError(args)

    def prepare(self,sha,base=None,review="review-one"):
        return ar._versioned_pr(self.repo,"item",sha,base or self.base,
                                review_id=review,state_dir=self.pins,actor="COO")

    def test_real_release_ci_timeout_then_same_pr_merge(self):
        first=self.candidate(self.base,"first render")
        with self.assertRaisesRegex(ar.ArticleReleaseError,"deadline"):
            ar.release(self.repo,"item",first,timeout=0,reviewer_role="coo",
                       review_id="review-one",state_dir=self.pins)
        second=self.candidate(self.base,"new render")
        actual=ar.release(self.repo,"item",second,timeout=1,reviewer_role="coo",
                          review_id="review-one",state_dir=self.pins)
        self.assertEqual(actual,first)
        self.assertEqual(self.git("rev-parse","HEAD"),first)
        self.assertEqual(len(self.prs),1)
        self.assertEqual(self.prs[0]["state"],"MERGED")

    def test_same_base_retry_reuses_first_exact_head_and_pr(self):
        first=self.candidate(self.base,"first render")
        self.assertEqual(self.prepare(first)[0],first)
        second=self.candidate(self.base,"new render")
        self.assertNotEqual(first,second)
        head,pr=self.prepare(second)
        self.assertEqual((head,pr["number"]),(first,1))
        self.assertEqual(len(self.prs),1)
        self.assertEqual(sum(a[:2]==("git","push") for a in self.calls),1)

    def test_lost_create_response_resumes_pinned_branch(self):
        first=self.candidate(self.base,"first")
        self.fail_create=True
        with self.assertRaisesRegex(ar.ArticleReleaseError,"transient create"):
            self.prepare(first)
        second=self.candidate(self.base,"second")
        self.assertEqual(self.prepare(second)[0],first)
        self.assertEqual(len(self.prs),1)

    def test_lost_created_response_and_base_advance_finds_old_pr_before_replacement(self):
        first=self.candidate(self.base,"first")
        self.fail_create_after=True
        with self.assertRaisesRegex(ar.ArticleReleaseError,"lost created PR response"):
            self.prepare(first)
        self.git("reset","--hard",self.base)
        (self.repo/"base").write_text("main advanced");self.git("commit","-qam","advance")
        base=self.git("rev-parse","HEAD");self.git("push","-q","origin","main")
        second=self.candidate(base,"rebuilt")
        self.hide_list=True
        self.assertEqual(self.prepare(second,base)[1]["number"],2)
        self.assertEqual([p["state"] for p in self.prs],["CLOSED","OPEN"])

    def test_real_base_advance_retires_old_exact_pr_before_new_branch(self):
        first=self.candidate(self.base,"first")
        self.prepare(first)
        self.git("reset","--hard",self.base)
        (self.repo/"base").write_text("new main");self.git("commit","-qam","advance")
        base=self.git("rev-parse","HEAD");self.git("push","-q","origin","main")
        second=self.candidate(base,"rebuilt")
        head,pr=self.prepare(second,base)
        self.assertEqual((head,pr["number"]),(second,2))
        self.assertEqual([p["state"] for p in self.prs],["CLOSED","OPEN"])
        close=next(i for i,a in enumerate(self.calls) if a[:3]==(ar.GH,"pr","close"))
        push=max(i for i,a in enumerate(self.calls) if a[:2]==("git","push"))
        self.assertLess(close,push)
        self.assertFalse(any("force" in x for a in self.calls if a[:2]==("git","push") for x in a))
        self.assertEqual(self.prepare(second,base)[1]["number"],2)

    def test_lost_retirement_response_does_not_open_new_pr_until_readback(self):
        first=self.candidate(self.base,"first")
        self.prepare(first)
        self.git("reset","--hard",self.base)
        (self.repo/"base").write_text("main advanced");self.git("commit","-qam","advance")
        base=self.git("rev-parse","HEAD");self.git("push","-q","origin","main")
        second=self.candidate(base,"rebuilt")
        self.fail_close=True
        with self.assertRaisesRegex(ar.ArticleReleaseError,"lost close response"):
            self.prepare(second,base)
        self.assertEqual([p["state"] for p in self.prs],["CLOSED"])
        self.assertEqual(self.prepare(second,base)[1]["number"],2)
        self.assertEqual([p["state"] for p in self.prs],["CLOSED","OPEN"])

    def test_unconfirmed_retirement_does_not_create_replacement(self):
        first=self.candidate(self.base,"first")
        self.prepare(first)
        self.git("reset","--hard",self.base)
        (self.repo/"base").write_text("main advanced");self.git("commit","-qam","advance")
        base=self.git("rev-parse","HEAD");self.git("push","-q","origin","main")
        second=self.candidate(base,"rebuilt")
        self.fail_close_before=True
        with self.assertRaisesRegex(ar.ArticleReleaseError,"close not completed"):
            self.prepare(second,base)
        self.assertEqual([p["state"] for p in self.prs],["OPEN"])
        self.assertEqual(self.prepare(second,base)[1]["number"],2)
        self.assertEqual([p["state"] for p in self.prs],["CLOSED","OPEN"])

    def test_unknown_remote_head_fails_closed(self):
        first=self.candidate(self.base,"first")
        self.prepare(first)
        second=self.candidate(self.base,"unknown")
        branch=self.prs[0]["branch"]
        self.git("push","-q","--force","origin",f"{second}:refs/heads/{branch}")
        third=self.candidate(self.base,"new")
        with self.assertRaisesRegex(ar.ArticleReleaseError,"not pinned"):
            self.prepare(third)
        self.assertEqual(len(self.prs),1)

    def test_changed_approval_has_new_identity(self):
        first=self.candidate(self.base,"first")
        self.prepare(first)
        second=self.candidate(self.base,"new",content="new-approved")
        self.prepare(second,review="review-two")
        self.assertEqual(len(self.prs),2)
        self.assertNotEqual(self.prs[0]["branch"],self.prs[1]["branch"])

    def test_known_pr_recovers_from_temporarily_empty_list(self):
        first=self.candidate(self.base,"first")
        self.prepare(first)
        self.hide_list=True
        second=self.candidate(self.base,"second")
        self.assertEqual(self.prepare(second)[0],first)
        self.assertEqual(len(self.prs),1)

    def test_changed_target_is_not_merged(self):
        first=self.candidate(self.base,"first")
        self.prepare(first)
        self.prs[0]["baseRefName"]="other"
        second=self.candidate(self.base,"second")
        with self.assertRaisesRegex(ar.ArticleReleaseError,"target changed"):
            self.prepare(second)
        self.assertEqual(len(self.prs),1)

    def test_closed_pr_is_not_reopened(self):
        first=self.candidate(self.base,"first")
        self.prepare(first)
        self.prs[0]["state"]="CLOSED"
        second=self.candidate(self.base,"new")
        with self.assertRaisesRegex(ar.ArticleReleaseError,"closed"):
            self.prepare(second)
        self.assertEqual(len(self.prs),1)

    def test_merged_exact_artifacts_reconciled_without_new_pr(self):
        first=self.candidate(self.base,"first")
        self.prepare(first)
        self.git("push","-q","origin","main")
        self.prs[0].update(state="MERGED",mergeCommit={"oid":first})
        self.assertEqual(ar._already_merged(self.repo,"item",first,self.prs[0]),first)
        self.assertEqual(len(self.prs),1)

    def test_merge_changed_artifact_is_not_reconciled(self):
        first=self.candidate(self.base,"first")
        self.prepare(first)
        self.git("push","-q","origin","main")
        second=self.candidate(first,"different",content="different")
        self.git("push","-q","origin","main")
        with self.assertRaisesRegex(ar.ArticleReleaseError,"differs"):
            ar._already_merged(self.repo,"item",first,{"mergeCommit":{"oid":first}})


if __name__=="__main__":
    unittest.main()
