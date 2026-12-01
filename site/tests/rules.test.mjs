import { after, before, test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { initializeTestEnvironment, assertFails, assertSucceeds } from "@firebase/rules-unit-testing";
import { collection, deleteDoc, doc, getDoc, getDocs, setDoc, serverTimestamp } from "firebase/firestore";
let env;
before(async () => {
  env = await initializeTestEnvironment({ projectId: "demo-data-engineer-job-radar", firestore: {
    host: "127.0.0.1", port: 8080, rules: readFileSync("firestore.rules", "utf8"),
  } });
  await env.clearFirestore();
  await env.withSecurityRulesDisabled(async context => {
    const db = context.firestore();
    await setDoc(doc(db,"privateConfig","owner"), {email:"owner@example.com"});
    await setDoc(doc(db,"privateConfig","viewers"), {emails:["viewer@example.com"]});
    await setDoc(doc(db,"trackerJobs","one"), {title:"Software Engineer"});
  });
});
after(async () => env?.cleanup());
function owner(email="owner@example.com", verified=true) {
  return env.authenticatedContext(email, {email, email_verified:verified,
    firebase: { sign_in_provider:"google.com" }}).firestore();
}
test("unauthenticated, other accounts and unverified emails cannot read jobs/history", async () => {
  for (const db of [env.unauthenticatedContext().firestore(), owner("other@example.com"), owner("owner@example.com",false),
    owner("viewer@example.com",false), owner("viewer@example.com.attacker.invalid"),
    env.authenticatedContext("password-user",{email:"viewer@example.com",email_verified:true,firebase:{sign_in_provider:"password"}}).firestore()]) {
    await assertFails(getDocs(collection(db,"trackerJobs")));
    await assertFails(getDocs(collection(db,"applications")));
    await assertFails(getDocs(collection(db,"openingDismissals")));
    await assertFails(getDoc(doc(db,"privateConfig","owner")));
  }
  await assertSucceeds(getDoc(doc(owner(),"trackerJobs","one")));
});
test("owner may only write valid user-owned application fields with server timestamps", async () => {
  const db = owner(), ref = doc(db,"applications","one");
  await assertSucceeds(setDoc(ref,{applied:true,appliedAt:serverTimestamp(),rejectionReceived:false,rejectedAt:null}));
  const previous = (await getDoc(ref)).data();
  await assertSucceeds(setDoc(ref,{...previous,rejectionReceived:true,rejectedAt:serverTimestamp()}));
  await assertFails(setDoc(ref,{...previous,title:"forged title"}));
  await assertFails(setDoc(ref,{...previous,appliedAt:new Date(0)}));
  await assertFails(setDoc(ref,{applied:false,appliedAt:null,rejectionReceived:true,rejectedAt:serverTimestamp()}));
  await assertFails(setDoc(doc(db,"applications","missing"),{applied:true,appliedAt:serverTimestamp(),rejectionReceived:false,rejectedAt:null}));
  await assertSucceeds(setDoc(ref,{applied:false,appliedAt:null,rejectionReceived:false,rejectedAt:null}));
});
test("tracker/config writes are admin-only and refresh requests have a strict shape", async () => {
  const db = owner();
  await assertFails(setDoc(doc(db,"trackerJobs","one"),{title:"forged"}));
  await assertSucceeds(getDoc(doc(db,"privateConfig","owner")));
  await assertFails(getDocs(collection(db,"privateConfig")));
  await assertFails(getDoc(doc(db,"privateConfig","viewers")));
  await assertFails(setDoc(doc(db,"privateConfig","owner"),{email:"other@example.com"}));
  await assertFails(setDoc(doc(db,"trackerMeta","status"),{complete:44}));
  await assertSucceeds(setDoc(doc(db,"refreshRequests","current"),{requestedAt:serverTimestamp()}));
  await assertFails(setDoc(doc(db,"refreshRequests","current"),{requestedAt:serverTimestamp(),command:"anything"}));
});
test("legacy direct records support all methods without changing history and reject invalid methods", async () => {
  const db = owner(), ref = doc(db,"applications","legacy");
  await env.withSecurityRulesDisabled(async context => {
    await setDoc(doc(context.firestore(),"trackerJobs","legacy"), {title:"Synthetic method fixture"});
    await setDoc(doc(context.firestore(),"applications","legacy"), {
      applied:true,appliedAt:new Date("2025-01-01T00:00:00Z"),
      rejectionReceived:true,rejectedAt:new Date("2025-01-02T00:00:00Z"),
    });
  });
  const original = (await getDoc(ref)).data();
  for (const method of ["both","referral","direct"]) {
    await assertSucceeds(setDoc(ref,{...original,method}));
    const saved = (await getDoc(ref)).data();
    assert.equal(saved.appliedAt.toMillis(),original.appliedAt.toMillis());
    assert.equal(saved.rejectedAt.toMillis(),original.rejectedAt.toMillis());
    assert.equal(saved.rejectionReceived,true);
  }
  for (const method of ["",null,42,[],{},true,"unknown"]) {
    await assertFails(setDoc(ref,{...original,method}));
  }
  await assertFails(setDoc(ref,{...original,method:"both",appliedAt:serverTimestamp()}));
  await assertFails(setDoc(ref,{...original,method:"referral",rejectedAt:serverTimestamp()}));
  await assertFails(setDoc(doc(owner("viewer@example.com"),"applications","legacy"),{...original,method:"both"}));
  await assertSucceeds(setDoc(ref,{applied:false,appliedAt:null,rejectionReceived:false,rejectedAt:null}));
  await assertSucceeds(setDoc(ref,{applied:true,method:"referral",appliedAt:serverTimestamp(),rejectionReceived:false,rejectedAt:null}));
});
test("owner can dismiss only existing openings with server timestamps and undo without changing jobs", async () => {
  const db = owner(), ref = doc(db,"openingDismissals","one");
  const original = (await getDoc(doc(db,"trackerJobs","one"))).data();
  await assertSucceeds(setDoc(ref,{dismissedAt:serverTimestamp()}));
  assert.ok((await getDoc(ref)).data().dismissedAt.toMillis() > 0);
  for (const data of [{}, {dismissedAt:new Date(0)}, {dismissedAt:serverTimestamp(),closed:true}]) {
    await assertFails(setDoc(ref,data));
  }
  await assertFails(setDoc(doc(db,"openingDismissals","missing"),{dismissedAt:serverTimestamp()}));
  await assertSucceeds(setDoc(ref,{dismissedAt:serverTimestamp()}));
  const viewer = owner("viewer@example.com");
  await assertSucceeds(getDoc(doc(viewer,"openingDismissals","one")));
  for (const denied of [viewer, owner("other@example.com"), owner("owner@example.com",false),
    env.unauthenticatedContext().firestore()]) {
    await assertFails(setDoc(doc(denied,"openingDismissals","one"),{dismissedAt:serverTimestamp()}));
    await assertFails(deleteDoc(doc(denied,"openingDismissals","one")));
  }
  await assertSucceeds(deleteDoc(ref));
  assert.equal((await getDoc(ref)).exists(),false);
  assert.deepEqual((await getDoc(doc(db,"trackerJobs","one"))).data(),original);
});
test("exact verified Google viewer can read workspace but cannot edit, refresh or enroll anyone", async () => {
  const db = owner("viewer@example.com");
  for (const name of ["trackerJobs","trackerMeta","applications","openingDismissals"]) {
    await assertSucceeds(getDocs(collection(db,name)));
  }
  await assertSucceeds(getDoc(doc(db,"refreshRequests","current")));
  await assertSucceeds(getDoc(doc(db,"privateConfig","owner")));
  await assertFails(getDoc(doc(db,"privateConfig","viewers")));
  await assertFails(getDocs(collection(db,"privateConfig")));
  for (const [collectionName,id,data] of [
    ["applications","one",{applied:true,appliedAt:serverTimestamp(),rejectionReceived:false,rejectedAt:null}],
    ["refreshRequests","current",{requestedAt:serverTimestamp()}],
    ["trackerJobs","one",{title:"forged"}],
    ["openingDismissals","one",{dismissedAt:serverTimestamp()}],
    ["trackerMeta","status",{complete:999}],
    ["privateConfig","viewers",{emails:["other@example.com"]}],
    ["privateConfig","owner",{email:"viewer@example.com"}],
  ]) await assertFails(setDoc(doc(db,collectionName,id),data));
});
