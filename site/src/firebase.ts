import { initializeApp } from "firebase/app";
import { getAuth, connectAuthEmulator } from "firebase/auth";
import { getFirestore, initializeFirestore, connectFirestoreEmulator } from "firebase/firestore";

export async function connect() {
  const response = await fetch("/config.json", { cache: "no-store" });
  if (!response.ok) throw new Error("Workspace is not configured. Firebase setup is required.");
  const config = await response.json();
  if (!config.projectId || !config.apiKey || !config.authDomain) throw new Error("Firebase configuration is incomplete.");
  const app = initializeApp(config);
  const auth = getAuth(app);
  const emulator = import.meta.env.DEV && config.emulator === true;
  const db = emulator ? initializeFirestore(app, { experimentalForceLongPolling: true }) : getFirestore(app);
  if (emulator) {
    connectAuthEmulator(auth, "http://127.0.0.1:9099", { disableWarnings: true });
    connectFirestoreEmulator(db, "127.0.0.1", 8080);
  }
  return { auth, db, emulator };
}
export type Connection = Awaited<ReturnType<typeof connect>>;
