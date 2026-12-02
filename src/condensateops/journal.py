from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import time

from .schema import ContractError, checksum, encode


DDL = '''
CREATE TABLE IF NOT EXISTS heads (id INTEGER PRIMARY KEY CHECK (id=1), revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS releases (
    revision INTEGER PRIMARY KEY, parent INTEGER NOT NULL, restored_from INTEGER,
    reason TEXT NOT NULL, published INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS profiles (
    stage TEXT NOT NULL, revision INTEGER NOT NULL, digest TEXT NOT NULL, rows TEXT NOT NULL,
    PRIMARY KEY (stage, revision));
CREATE TABLE IF NOT EXISTS bindings (
    release INTEGER NOT NULL REFERENCES releases(revision), stage TEXT NOT NULL, profile INTEGER NOT NULL,
    PRIMARY KEY (release, stage), FOREIGN KEY (stage, profile) REFERENCES profiles(stage, revision));
CREATE TABLE IF NOT EXISTS postings (
    stage TEXT NOT NULL, profile INTEGER NOT NULL, token TEXT NOT NULL, ref TEXT NOT NULL,
    PRIMARY KEY(stage, profile, token, ref), FOREIGN KEY (stage, profile) REFERENCES profiles(stage, revision));
CREATE TABLE IF NOT EXISTS withdrawals (
    ref TEXT PRIMARY KEY, blocked INTEGER NOT NULL CHECK (blocked IN (0, 1)), revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS commands (command_id TEXT PRIMARY KEY, digest TEXT NOT NULL, receipt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lookups (
    id INTEGER PRIMARY KEY, actor TEXT NOT NULL, revision INTEGER NOT NULL, thread TEXT,
    clue TEXT, scope TEXT NOT NULL, search_at INTEGER NOT NULL, count INTEGER NOT NULL,
    experiment TEXT, arm TEXT, outcome_epoch TEXT);
CREATE INDEX IF NOT EXISTS conversation_latest ON lookups(actor, thread, id DESC);



INSERT OR IGNORE INTO heads VALUES (1, 0);
INSERT OR IGNORE INTO releases VALUES (0, 0, NULL, 'initial', 0);
'''


class InspectionLedger:
    def __init__(self, filename):
        self.filename = Path(filename)
        self.filename.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(DDL)

    def connect(self):
        db = sqlite3.connect(self.filename, timeout=6, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    @contextmanager
    def transaction(self, *, change=False):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE' if change else 'BEGIN')
            try:
                yield db
            except BaseException:
                db.rollback()
                raise
            else:
                db.commit()

    @staticmethod
    def head(db):
        return db.execute('SELECT revision FROM heads WHERE id=1').fetchone()[0]

    @staticmethod
    def read_profiles(db, release):
        projection = """
            SELECT json_group_object(p.stage, json_array(p.revision, p.digest, json(p.rows)))
            FROM profiles p JOIN bindings b ON b.stage=p.stage AND b.profile=p.revision
            WHERE b.release = ?
        """
        return json.loads(db.execute(projection, [release]).fetchone()[0])

    @staticmethod
    def find_refs(db, stage, profile, branch_terms):
        return {
            reference for (reference,) in db.execute("""
                SELECT DISTINCT ref FROM postings
                JOIN json_each(?) selected ON selected.value=postings.token
                WHERE stage=? AND profile=?
            """, (encode(branch_terms), stage, profile))
        }

    @staticmethod
    def withdrawal_refs(db):
        return set(json.loads(db.execute('SELECT json_group_array(ref) FROM withdrawals WHERE blocked<>0').fetchone()[0]))

    @staticmethod
    def load_replay(db, command_id, digest):
        command = db.execute('SELECT receipt, digest=? FROM commands WHERE command_id=?', [digest, command_id]).fetchone()
        if not command:
            return None
        receipt, unchanged = command
        if unchanged:
            return json.loads(receipt)
        raise ContractError('command_conflict', command_id)

    @staticmethod
    def build_profile(db, stage, revision, before, rows, index):
        checksum_value = checksum(rows)
        envelope = encode(rows)
        db.execute('INSERT INTO profiles(stage,revision,digest,rows) VALUES(?,?,?,?)', [stage,revision,checksum_value,envelope])
        if index:
            previous_rev, previously = before
            db.execute("""
                INSERT INTO postings(stage,profile,token,ref)
                SELECT stage, ?, token, ref FROM postings saved
                WHERE saved.stage=? AND saved.profile=? AND EXISTS(
                    SELECT 1 FROM json_each(?) fresh JOIN json_each(?) previous
                      ON previous.value = fresh.value
                    WHERE json_extract(fresh.value,'$.ref')=saved.ref)
            """, [revision,stage,previous_rev,envelope,encode(previously)])
            refs = {ref for (ref,) in db.execute('SELECT DISTINCT ref FROM postings WHERE stage=? AND profile=?', [stage,revision])}
            tuples = [(stage,revision,token,ref) for ref,token in index(row for row in rows if row['ref'] not in refs)]
            db.executemany('INSERT OR IGNORE INTO postings(stage,profile,token,ref) VALUES(?,?,?,?)',tuples)
        return checksum_value

    @staticmethod
    def commit_release(db, revision, previous_round, base, reason, bindings, withdrawals):
        db.execute('INSERT INTO releases VALUES(?,?,?,?,unixepoch())',[revision,previous_round,base,reason])
        db.execute('INSERT INTO bindings SELECT ?,key,value FROM json_each(?)',[revision,encode(bindings)])
        db.execute("""
            INSERT INTO withdrawals SELECT key,value,? FROM json_each(?) WHERE 1
            ON CONFLICT(ref) DO UPDATE SET blocked=excluded.blocked, revision=excluded.revision
        """,[revision,encode(withdrawals)])
        db.execute('UPDATE heads SET revision = (SELECT MAX(revision) FROM releases) WHERE id=1')

    @staticmethod
    def remembered(db, demand):
        if not demand.thread:
            return {}
        row = db.execute('''SELECT clue, scope, search_at FROM lookups
                            WHERE actor=? AND thread=? AND scope=? AND search_at <= ?
                            ORDER BY search_at DESC, id DESC LIMIT 1''',
                         (demand.actor, demand.thread, demand.scope, demand.at)).fetchone()
        return dict(row) if row else {}



    @staticmethod
    def record_lookup(db, demand, revision, clue, results, allocation):
        experiment, arm, epoch = allocation or (None, None, None)
        cursor = db.execute('''INSERT INTO lookups(actor, revision, thread, clue, scope, search_at, count,
                                                   experiment, arm, outcome_epoch) VALUES (?,?,?,?,?,?,?,?,?,?)''',
                            (demand.actor, revision, demand.thread, clue if demand.thread else None, demand.scope,
                             demand.at, results, experiment, arm, epoch))
        return cursor.lastrowid
