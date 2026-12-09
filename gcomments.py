"""Comment threads, the part gsheets and gdocs share.

The Sheets and Docs APIs serve a file's comment threads themselves, with no
Drive scope (REFERENCE.md, "Comments: which cell"). A read with
`commentsViewMode` returns every thread with the id of the anchor it hangs on,
and each tab lists where its anchors are; `batchUpdate` creates threads,
answers, resolves and reopens them. Each CLI turns an anchor into a place of
its own kind, a cell or an index range; what is the same for both lives here.
"""

import html
import json
import sys

from gauth import ToolError

# What a thread read asks for, alongside whatever the CLI needs to place it.
THREAD_FIELDS = ("comments(commentId,anchorId,status,plainTextQuote,"
                 "headPost(content,createTime,updateTime,author(displayName)),"
                 "replies(postId,content,commentAction,createTime,updateTime,"
                 "author(displayName),deleted))")

# A reply's commentAction, as `comments` has always called it.
ACTIONS = {"RESOLVE": "resolve", "REOPEN": "reopen"}


def including_comments(request):
    """A read that also returns the threads, with the parameter added by hand.

    Client libraries before 2.201.0 refuse `commentsViewMode` as an unexpected
    argument, and 2.201.0 needs Python 3.10 – so on Apple's 3.9 (measured
    2026-10-11) the parameter goes onto the URI instead.
    """
    request.uri += ("&" if "?" in request.uri else "?") + \
        "commentsViewMode=COMMENTS_VIEW_MODE_INCLUDED"
    return request


def record(thread):
    """A thread's own fields, as both listings return them after where it is."""
    head = thread.get("headPost") or {}
    replies = thread.get("replies") or []
    return {
        "resolved": thread.get("status") == "RESOLVED",
        "author": (head.get("author") or {}).get("displayName", ""),
        "created": head.get("createTime", ""),
        "modified": max((p.get("updateTime") or "" for p in [head, *replies]), default=""),
        "text": head.get("content") or "",
        # Unlike the posts, the quote arrives HTML-escaped (measured).
        "quoted": html.unescape(thread.get("plainTextQuote") or ""),
        "replies": [{"id": r.get("postId"), "created": r.get("createTime", ""),
                     "author": (r.get("author") or {}).get("displayName", ""),
                     "text": r.get("content") or "", "action": ACTIONS.get(r.get("commentAction"))}
                    for r in replies if not r.get("deleted")],
    }


def first_response(replies, kind, key):
    """What a one-request `batchUpdate` answered under `kind` – the thread or post made."""
    return ((replies or [{}])[0].get(kind) or {}).get(key) or {}


def newest_first(placed):
    """The threads as the listing has always printed them."""
    return sorted(placed, key=lambda c: c["created"], reverse=True)


def thread_lines(where, c, remark=""):
    """One thread as `comments` prints it: where, state, id and author, then the text."""
    stamp = c["created"][:16].replace("T", " ")
    lines = [f"{where}  {'resolved' if c['resolved'] else 'open'}  id={c['id']}  "
             f"{c['author']}, {stamp} UTC"]
    lines += [f"  {remark}"] if remark else []
    lines += [f"  {line}" for line in (c["text"] or "").splitlines() or [""]]
    for r in c["replies"]:
        action = {"resolve": " (marked resolved)", "reopen": " (reopened)"}.get(r["action"], "")
        body = (r["text"] or "").splitlines() or [""]
        lines.append(f"  > {r['author']}, {r['created'][:16].replace('T', ' ')} UTC{action}"
                     f"{': ' + body[0] if body[0] else ''}")
        lines += [f"    {line}" for line in body[1:]]
    return lines


class Threads:
    """The comment methods, for a class supplying `_thread_read(fields)`, a read
    of the file with its threads, and `batch(requests)`, its `batchUpdate`
    returning the replies.
    """

    def reply(self, comment, text):
        """Answer a thread by its id, as `comments` lists it."""
        if not (text or "").strip():
            raise ToolError("reply: the text is empty")
        return self._reply(comment, {"content": text})

    def resolve(self, comment, text=""):
        """Mark a thread resolved – a reply carrying the action, text optional.

        Returns None and sends nothing when the thread already is. Google takes a
        second resolve without complaint and adds another status line to the
        thread – measured, likewise a second reopen – which is how a script run
        twice would litter every thread it touched. The check costs one read.
        """
        return self._set_state(comment, "resolve", text)

    def reopen(self, comment, text=""):
        """Reopen a resolved thread, the same way – None when it is already open."""
        return self._set_state(comment, "reopen", text)

    def _set_state(self, comment, action, text):
        found = self._thread_read("comments(commentId,status)").get("comments") or []
        now = next((t for t in found if t.get("commentId") == comment), None)
        if now is None:
            raise ToolError(f"no comment {comment!r} on this file – `comments --all` lists "
                            f"every thread with its id")
        if (now.get("status") == "RESOLVED") == (action == "resolve"):
            return None
        return self._reply(comment, {"commentAction": action.upper(),
                                     **({"content": text} if text else {})})

    def _reply(self, comment, post):
        """Post a reply carrying `post`, returning the post Google made."""
        return first_response(
            self.batch([{"addCommentReply": {"commentId": comment, "post": post}}]),
            "addCommentReply", "post")


COMMANDS = ("comments", "reply", "resolve", "reopen")
NEEDED = {"reply": 2, "resolve": 1, "reopen": 1}


def run_command(cmd, target, args, flags, lines):
    """The comment commands' output, the same in both CLIs – `lines` renders a thread."""
    if cmd == "comments":
        found = target.comments()
        shown = found if "--all" in flags else [c for c in found if not c["resolved"]]
        if "--json" in flags:
            print(json.dumps(shown, ensure_ascii=False))
        elif not shown:
            print("no comments" if not found else "no open comments")
        else:
            print("\n\n".join("\n".join(lines(c)) for c in shown))
        if len(found) > len(shown):
            # This goes to stderr, so that --json output stays parseable.
            print(f"{len(found) - len(shown)} resolved thread(s) not shown – --all includes them",
                  file=sys.stderr)

    elif cmd == "reply":
        target.reply(args[0], " ".join(args[1:]))
        print(f"replied to comment {args[0]}")

    else:
        text = " ".join(args[1:])
        if getattr(target, cmd)(args[0], text) is None:
            state = "resolved" if cmd == "resolve" else "open"
            print(f"comment {args[0]} is already {state} – nothing sent"
                  + (", the text included: `reply` posts it on its own" if text else ""))
        else:
            print(f"{cmd}{'d' if cmd == 'resolve' else 'ed'} comment {args[0]}")
