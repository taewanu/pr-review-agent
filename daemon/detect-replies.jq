. as $all
# Acknowledgment sentinels can be on replies or on their parent findings.
| [.[] | (.body // "") | scan("pr-review-agent:(?:addressed|reply):([0-9]+)") | .[0]]
  as $addressed
| (map({key: (.id | tostring), value: .}) | from_entries) as $by_id
| map(
    # Bind .id to $cur first; piping into $addressed shifts `.` to the array,
    # so a naked `.id` inside `index(...)` would fail.
    . as $cur
    | select(
        $cur.in_reply_to_id != null
        and ($by_id[($cur.in_reply_to_id | tostring)].user.login == $login)
        # The daemon posts as a bot, so author type excludes its acks even without a sentinel.
        and (($cur.user.type // "") != "Bot")
        and (($addressed | index($cur.id | tostring)) | not)
      )
    | . as $op
    | ($by_id[($op.in_reply_to_id | tostring)]) as $parent
    | ($parent.line // $parent.original_line) as $endL
    | ($parent.start_line // $parent.original_start_line // $endL) as $startL
    | {
        parent_finding: {
          comment_id: ($parent.id | tostring),
          path: $parent.path,
          line: $startL,
          end_line: $endL,
          body: $parent.body
        },
        operator_reply: {
          comment_id: ($op.id | tostring),
          body: $op.body
        }
      }
  )
