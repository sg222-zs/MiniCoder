//! The API keys, in the keychain of the system: Keychain on macOS, Credential Manager
//! on Windows, and on Linux what offers the Secret Service (GNOME Keyring, KWallet).
//! One entry holds all of them, so the user is asked to unlock it only once.

use std::collections::BTreeMap;
use std::sync::Mutex;

use keyring::v1::{Entry, Error};

static CHANGING: Mutex<()> = Mutex::new(()); // two changes at a time would lose one

fn entry() -> Result<Entry, Error> {
    Entry::new("io.github.sg222-zs.minicoder", "api-keys")
}

fn read() -> Result<BTreeMap<String, String>, Error> {
    match entry()?.get_password() {
        Ok(text) => Ok(serde_json::from_str(&text).unwrap_or_default()),
        Err(Error::NoEntry) => Ok(BTreeMap::new()),
        Err(e) => Err(e),
    }
}

/// ID of the model service -> its key. Empty also if there is no keychain: the user
/// then hears that a key is missing. May ask the user to unlock it.
pub fn load() -> BTreeMap<String, String> {
    read().unwrap_or_default()
}

/// None deletes it. The error is for the user.
pub fn store(id: &str, key: Option<&str>) -> Result<(), String> {
    let _changing = CHANGING.lock().unwrap();
    let done = read().and_then(|mut keys| {
        let before = keys.clone();
        match key {
            Some(key) => keys.insert(id.into(), key.into()),
            None => keys.remove(id),
        };
        if keys == before {
            return Ok(());
        }
        entry()?.set_password(&serde_json::to_string(&keys).unwrap_or_default())
    });
    match done {
        Ok(()) => Ok(()),
        Err(Error::NoDefaultStore) if key.is_none() => Ok(()),
        Err(Error::NoDefaultStore) => Err("no keychain / 没有可用的钥匙串".into()),
        Err(e) => Err(e.to_string()),
    }
}
