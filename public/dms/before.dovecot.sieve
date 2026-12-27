require ["envelope", "fileinto", "mailbox"];

# Spam goes to Junk, except in the archive queue: the puller must see every message.
if allof (header :is "X-Spam" "Yes", not envelope :matches "to" "archive-queue*") {
  fileinto :create "Junk";
  stop;
}
