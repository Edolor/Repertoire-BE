"""The spam rule, against messages like the ones the form gets.

A real enquiry in the spam box is far worse than spam in the inbox, so the
real messages are the ones that must never move. Add to both lists when the
rule gets one wrong.
"""
import importlib
import time
from unittest import mock

from django.apps import apps
from django.core import mail
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from contact.models import Contact
from contact.spam import looks_like_spam

REAL = [
    ("Priya Raman", "priya.raman@northbank.example",
     "Hi Mena, I'm a recruiter at Northbank. We have an opening for an AI engineer on our "
     "platform team and your website stood out. Are you free for a quick call this week? "
     "The job description is here: https://jobs.northbank.example/ai-engineer"),
    ("Tom Becker", "tom@talentbridge.example",
     "I came across your website and we can offer you an interview for a senior role. Our "
     "client is a digital marketing company in Toronto. Could you send your resume?"),
    ("Amara Obi", "amara.obi@ontariotechu.example",
     "Hello, I am a student in your Friday tutorial. I could not find the slides for the "
     "trust systems lab, are they on your website?"),
    ("Luis Ortega", "luis@ortegabakery.example",
     "Hi! I run a small bakery and our website is very old. We need someone to redesign it "
     "and maybe help with SEO so we show up on Google. How much would you charge? "
     "Our site is www.ortegabakery.example"),
    ("Hannah Wolfe", "hannah@brightpath.example",
     "Our agency offers SEO services to law firms in Ottawa. One of them wants an assistant "
     "like the one on your website. Do you take on projects like that?"),
    ("Sam", "sam.k@mail.example", "hey, nice site!"),
    ("J", "j@mail.example", "call me"),
    ("Nguyễn Văn Đức", "duc.nguyen@mail.example",
     "Chào anh, em rất thích bài viết của anh về autoencoder. Anh có thể chia sẻ mã nguồn "
     "không? Em cảm ơn anh."),
    ("Seo Ji-woo", "seo.jiwoo@mail.example",
     "Hello, my name is Seo Ji-woo and I read your paper on your website. Could you share "
     "the dataset? The link https://doi.org/10.0000/abc does not open for me."),
    ("李雷", "lilei@mail.example", "你好，我对你的项目很感兴趣，可以联系我吗？"),
    ("Oluwaseun Adébáyò", "seun@startup.example",
     "We are building a lending product and want help with our fraud model. What is your "
     "availability in January? We can provide sample data and pay your usual rate."),
    ("Claire Dubois", "claire@conf.example",
     "We would love to have you speak at our conference in Montreal, and to write a guest "
     "post for our engineering blog before it. Travel is covered, free of charge for speakers."),
    ("Marcus Lee", "marcus@mail.example",
     "Small thing: your domain has no www redirect and your SEO title is missing on the "
     "projects page. Lighthouse report: https://pagespeed.example/r/1. Great work otherwise."),
    ("Fatima Zahra", "fatima@clinic.example",
     "Our clinic wants to rank patient calls by urgency. We saw the helpdesk article on your "
     "site. Can you help us build something similar? Budget is around $5,000."),
    ("Ben", "ben@friend.example",
     "Your domain expires next month according to whois, don't forget to renew it! "
     "https://who.example/aghoghomena.com"),
    ("Dana Whitfield", "dana@whitfieldmarketing.example",
     "I lead a marketing agency. We provide web design for dentists and are looking for "
     "someone to add a chatbot to our packages. What are your rates?"),
]

# Harder ones: honest senders who use the same words a pitch does.
REAL_WITH_TRADE_WORDS = [
    "Hi Mena, I run an SEO agency and we'd love to hire an AI engineer part time to automate "
    "our keyword research. We offer remote work and $80 an hour. Would that interest you?",
    "We're a web design studio in Toronto. We can offer you a contract to build the backend "
    "for a client, about $6,000. Your website shows exactly the skills we want. "
    "https://studio.example",
    "Hi, I saw your blog post on RAG evaluation and it helped me a lot. I wrote a follow up "
    "on my site with a link to yours: https://myblog.example/rag",
    "I'd love to invite you to write a guest post on our engineering blog. We pay $400 per "
    "article and can help you promote your website. https://eng.example/write",
    "Hello, my company does digital marketing and we want to add an assistant to our website "
    "like yours. How much does it cost and how long does it take?",
    "I represent a company interested in buying your domain aghoghomena.com. Would you "
    "consider an offer of $500?",
    "Hi, your website doesn't rank on Google for your own name, thought you should know. You "
    "could add a sitemap. Cheers, Ife",
    "Hey Mena it's Tobi from Azul. We can help you move your website to the new server this "
    "weekend if you want, call me",
    "I'm a professor at Ontario Tech. Would you give a guest lecture on SEO poisoning "
    "attacks? We can provide an honorarium of $200.",
    "Working on a school project about web development and would like to interview you for 10"
    " minutes about how you built your website. https://forms.example/x",
    "We provide staffing for banks. Role: Senior AI Engineer, $140k. Our client wants someone"
    " who has built search ranking systems and web development experience. Your website is "
    "great. Apply: https://jobs.example/1 https://jobs.example/2",
    "Can we use your autoencoder figure in our paper? We will credit your website with a "
    "backlink.",
    "Buenos días, necesito ayuda con el SEO de mi tienda. ¿Hace usted ese trabajo? "
    "www.tienda.example",
    "Hello. We need a freelancer to improve search on our store. Our organic traffic dropped "
    "40% and we pay well. Is your business open to new clients?",
    "Your contact form is broken on Safari and the domain registration email in whois "
    "bounces. We can help you debug if useful. https://imgur.example/a "
    "https://imgur.example/b",
    "Hi Mena, we're a small agency that builds websites for charities. We provide web design "
    "but not AI, and a client wants a chatbot. Could we partner? Our work: "
    "https://agency.example",
    "Hey, I can help you get more visitors to your thesis page, my lab runs a newsletter. "
    "Send me a paragraph! https://lab.example",
    "Your website is down. I also saw that your domain expires tomorrow. Please renew it! "
    "https://who.example",
    "Hello Mr Akasukpe, I am an SEO specialist looking to move into machine learning. Which "
    "courses would you suggest? I found your website through Google.",
    "Our startup offers an SEO tool and we want you to review our ranking model. We'd pay "
    "$2,000 for a two week review. Details: https://tool.example/brief",
    "Could I translate your article into French and publish it on my blog? I'd include a "
    "backlink to your website.",
    "Your work on search ranking is great. We want to improve our Google ranking model at "
    "Google Toronto, haha. Coffee next week?",
    "We'd like to get your quote for a website redesign plus basic SEO for our church. We "
    "have about $1500.",
    "I'm organizing DevFest Oshawa. We can get you a speaker slot, travel is free of charge, "
    "and we will promote your website. Topic could be AI and SEO. https://devfest.example",
    "I am from a digital marketing company. We will build an internal agent and want your "
    "business to bid for it. Deadline Jan 15. RFP: https://rfp.example",
    "Hi, I bought a website design template from you? Not sure if this is the right person. I"
    " paid at $49 and got no email. Is this your business?",
    "Your blog is great, I'd like to contribute a guest article about federated learning. I'm"
    " a PhD candidate at Waterloo.",
    "Hi, wondering if you do web development? My cousin's shop needs a site, low cost if "
    "possible, www.shop.example",
    "Hello, I run marketing at a dental group. We want to improve our Google ranking and "
    "heard you built AI search tools. Can you quote us? https://dental.example",
    "Hi Mena! Loved your talk. I noticed the SEO description on your website still says "
    "student. Also, we can grow your network at our meetup, free pizza! "
    "https://meetup.example",
    "I'm building a tool for SEO agencies that finds backlinks automatically and need advice "
    "on embeddings. I'd pay for an hour. Is your business taking clients?",
    "We are a web development agency in Lagos and we offer mentorship to students. Would you "
    "mentor for our program? Your website is inspiring. https://mentor.example",
    "Your domain is going to expire soon, whois says 3 Jan. I almost missed renewing mine "
    "last year! Failure to renew was a nightmare. www.whois.example",
    "Hey, I run a job board for web developers. We'd like to feature you. It's free of cost. "
    "Would that help your business? https://board.example",
    "Our company website design is dated. We have a fixed price budget of $3000. Do you do "
    "web design or know somebody?",
    "I'm a journalist writing about SEO spam and organic traffic scams. Did you receive "
    "offers of guaranteed first page Google results? I'd like to quote you.",
    "Hi, following up on our call: we can improve your offer to $120k and the start date is "
    "flexible. Regards, Joan",
    "Hi, I supervise a capstone at UOIT on web development. We need an industry sponsor. No "
    "obligation, a short call is enough. https://capstone.example",
    "Bonjour, notre agence de marketing digital cherche un développeur IA. Votre site web est"
    " très bien. https://agence.example",
    "Small bug: the resume link on your website 404s, and "
    "https://aghoghomena.example/robots.txt blocks everything so you'll lose Google rankings.",
    # Senders with a company, a price and a link, asking for the owner's work.
    "Hi Mena, we are a digital marketing agency in Toronto and your site caught my eye. We'd "
    "like to bring you on to build a RAG chatbot for our clients. Our agency has a fixed "
    "price budget of about 8k. Could we book a call? https://northpeak.example",
    "Hello, I run a small bakery. We are planning a website redesign and I would like a "
    "quote. Our company saw your website and the assistant on it, and we want the same thing. "
    "Is there a fixed price or do you bill hourly? Our current one is https://breadco.example",
    "Hi, I'm building an SEO tool with LLM agents and saw your blog on agent evals. We "
    "provide audits to shops today and our pricing is per seat. Would you be open to a "
    "contract to build the agent layer? https://rankly.example",
    "Hey Mena, it's Tolu from Babcock. Your site is great but it does not show up on the "
    "first page of Google when I search your name. I can improve your meta tags if you like, "
    "free of charge, WhatsApp me.",
    "Hi, I lead engineering at a web development company. We provide web development and AI "
    "for banks. We would like to work with you as a subcontractor on an agent project; "
    "pricing is flexible. Your site shows exactly the skills missing from our team. "
    "www.studio.example",
    "Hello Mena, I edit an ML newsletter. We'd love to have you write a guest post on agent "
    "security. We offer a guest post fee of $300 and high-quality articles get promoted. "
    "Details at https://mlweekly.example. Your blog post on tool approval is why I'm writing.",
    "Hi, just a heads up: I tried your site this morning and the browser says your domain is "
    "about to expire within 5 days. You may want to renew your domain. Here is a screenshot: "
    "https://imgur.example/abc",
    "Hello, I study SEO poisoning attacks against RAG systems. We provide a dataset of "
    "backlink farms at https://github.example/x with high-quality content labels. Your site "
    "mentions agentic security; would you like to collaborate?",
    "Hi, I own a Shopify store. Our organic traffic fell 40% after the update and our agency "
    "can't explain it. Can you build a tool that finds why? What are your prices? The store "
    "is at https://shop.example and I found your site through LinkedIn.",
    "Hi Mena, I'm with a digital marketing company called Brightline. We are a growing agency "
    "and want an AI engineer to lead our agents team, $140k from day one, "
    "https://brightline.example/jobs. Your site is impressive. Free Thursday?",
    "Hi, I'm writing about how AI answers cut web traffic for publishers. We'd love to quote "
    "you. Your site has a good explainer on retrieval. Our company is The Ledger: "
    "https://ledger.example. Reply within 3 days if possible.",
    "Hi Mena, following up on the website development you did for us last year. Our company "
    "would like to renew at the same fixed price. Can you confirm it on WhatsApp? Our site: "
    "https://clinic.example",
    "Hello, I'm a dentist in Oshawa. Our clinic website doesn't rank on Google and I was told "
    "AI could help. What are your prices for a chatbot and SEO services? Is there a free "
    "consultation? www.smiles.example",
    "Hey, I maintain an open source SEO crawler. We provide an MCP server too. Your blog post "
    "on evals was great, could we add your eval harness? Repo: "
    "https://github.example/crawler. No obligation of course.",
    "Hello, we are a small non-profit company for newcomers in Durham. We want a web design "
    "with an assistant like the one on your site. We can only do a low cost project, about "
    "$1500. Would you be interested? https://durhamnewcomers.example",
    "I need a website redesign for my company. Do you do fixed price? My WhatsApp is 555 "
    "0100.",
    "Hi, we want a web development contractor at our company. We provide remote work and "
    "pricing is at your discretion. Saw your website. https://x.example",
    "Hi Mena, I run a web design studio in Whitby. Our agency gets asked for AI chatbots and "
    "we don't do them. Could we refer clients to you? What is your pricing? Our work: "
    "https://whitbyweb.example",
    "Hi Mena, I run a web design studio in Whitby and clients keep asking us for chatbots. "
    "Could we send that work your way? Let me know what you charge.",
    "Hello, saw your talk on agent security. Our agency does digital marketing for hospitals "
    "and we want an assistant like the one on your site. What would it cost? "
    "https://carereach.example",
    "Hi, we met at the Oshawa meetup. I do web development for small shops and would love to "
    "work together on an AI project. My portfolio: https://ade.example",
    "Hi Mena, I'm the owner of a plumbing company. Our website redesign stalled and a friend "
    "said you could finish it. What are your prices? You can reach me on WhatsApp.",
    "Hello, we're a digital marketing agency building an internal RAG tool over client "
    "reports. Your blog post on hybrid search is the clearest I've read. Do you offer "
    "consulting, and at what pricing?",
    "Your domain certificate expired this morning, so your site shows a warning in Chrome. "
    "Thought you'd want to know! Screenshot: https://img.example/1",
    "I'm a product manager at an SEO company in Toronto. We are a team of 30 and we want to "
    "add LLM agents to our product. Would you be open to a contract? https://serply.example",
    "Hey, can you build a chatbot for our store? We get about 20k web visitors a month. We "
    "offer revenue share or a fixed price. https://kicks.example",
    "Hi Mena, I'd like to republish your article on prompt injection as a guest post on our "
    "engineering blog, with credit. We are a security company in Ottawa: "
    "https://shieldwork.example",
    "Hello, I came across your site while looking for someone who does web development with "
    "AI. Is there a free consultation? Our business is https://mapleleaflaw.example.",
    "Hi, I'm organising a panel on digital marketing and AI at Durham College. We'd like you "
    "to speak. We are a non-profit company and can pay a small fee. Details: "
    "https://panel.example",
    "Dear Mena, my SEO agency was just hit by a prompt injection attack through our content "
    "tool. We provide it to 200 customers. Your blog says this is your area. Can we get an "
    "urgent call within 2 days?",
    "Hi, please send me your resume. We're hiring an AI engineer for a digital marketing "
    "platform. https://brightline.example/jobs",
    "We need a web developer who knows LLMs. The project is a website redesign with a support "
    "assistant. Budget $6,000.",
    "Hi! Loved the reading room site. Who did the web design? We are an architecture company "
    "and want something like it for our site. www.formline.example",
    "Our agency lost a client to final notice emails about SEO. Can you build a filter for "
    "our company? What are your prices? https://a.example",
    "Do you sell link building tools? My company got a spam offer that says they will "
    "increase your sales. Is it a scam? https://scam.example",
    "We provide web traffic data for city planners and need an ML engineer. Pricing per "
    "project. Your site looks right for us. https://roads.example",
]

SPAM = [
    ("Jessica Parker", "jessica@rankboosters.example",
     "Hi, I was looking at your website and noticed it is not ranking on Google. We can help "
     "you reach the first page with our affordable SEO packages. Reply for a free audit."),
    ("Mark Wilson", "mark.wilson@mail.example",
     "I would like to publish a guest post on your website with a dofollow link to our client. "
     "The article is unique and high quality. How much do you charge for a sponsored post?"),
    ("Domain Services", "notice@domainrenew.example",
     "FINAL NOTICE: your domain aghoghomena.com is about to expire. Failure to renew your "
     "domain registration will remove it from search engines. Pay now: https://renew.example/a"),
    ("Aarav Sharma", "aarav@webdesign.example",
     "Hello Sir, we are a web design and development company based in India. We can redesign "
     "your website at a very low cost. Our packages start at $199. Can I send you a quote?"),
    ("Traffic", "sales@visitors.example",
     "Get 10,000 targeted visitors to your website for only $39! Order now at "
     "https://visitors.example/buy and see results in 24 hours, guaranteed."),
    ("Emily", "emily@outreach.example",
     "I can get you high authority backlinks, DA 50+, for your site. Prices start at $20 per "
     "link. Samples: https://a.example https://b.example"),
    ("Olivia Brown", "olivia@mail.example",
     "We provide link insertion and guest posting on your blog and pay per post. Interested? "
     "Contact me on WhatsApp +1 555 0100."),
    ("Kevin", "kevin@growthleads.example",
     "Your website is losing customers. Our digital marketing agency will boost your traffic "
     "and increase your sales. Book a free consultation: https://growth.example/book"),
    ("Sophia", "sophia@mail.example",
     "Do you want more organic traffic? I'll improve your Google ranking within 30 days or "
     "your money back. No obligation, just reply yes."),
    ("Rahul", "rahul@seoexpert.example",
     "I am an SEO expert. I found errors on your website that hurt your search engine "
     "rankings. I can send you a free SEO report with pricing."),
    ("Web Team", "info@pixelsites.example",
     "Your website looks outdated. We’ll build you a modern mobile friendly website design "
     "for a fixed price of $299. See our portfolio: http://pixel.example To unsubscribe reply STOP"),
    ("Daniel", "daniel@listing.example",
     "Submit aghoghomena.com to 500 search engines and directories. We offer search engine "
     "submission that brings website traffic to your domain. Click here https://submit.example"),
    ("Grace", "grace@content.example",
     "Hi there, I came across your blog and would love to contribute a guest article with one "
     "do-follow backlink. It is free of cost and 100% unique content for your site."),
    ("Leo", "leo@mail.example",
     "We specialize in link building and on-page SEO. Our services helped many sites like "
     "yours. We will increase your domain authority. Affordable monthly plans, 20% off."),
    ("Lina", "lina@mail.example",
     "We offer guest posting on 5,000 high DA websites starting at $20 per link."),
    ("DNS Desk", "desk@dns.example",
     "URGENT: renew your domain today to avoid losing your website. Final notice. "
     "https://dns.example/pay"),
]


class SpamRuleTests(SimpleTestCase):
    def test_real_messages_stay_in_the_inbox(self):
        for name, email, message in REAL:
            with self.subTest(name=name):
                self.assertFalse(looks_like_spam(name, email, message))

    def test_trade_words_alone_do_not_make_spam(self):
        for message in REAL_WITH_TRADE_WORDS:
            with self.subTest(message=message[:50]):
                self.assertFalse(looks_like_spam("Ada", "ada@example.com", message))

    def test_pitches_are_spam(self):
        for name, email, message in SPAM:
            with self.subTest(name=name):
                self.assertTrue(looks_like_spam(name, email, message))

    def test_no_single_word_is_enough(self):
        for message in ("SEO", "backlinks", "guest post", "https://a.example https://b.example",
                        "unsubscribe", "your website", "SEO SEO SEO SEO SEO", "", " "):
            with self.subTest(message=message):
                self.assertFalse(looks_like_spam("Ada", "ada@example.com", message))

    def test_letter_case_and_curly_quotes_do_not_matter(self):
        name, email, message = SPAM[8]
        self.assertTrue(looks_like_spam(name, email, message.upper()))
        self.assertTrue(looks_like_spam(name, email, message.replace("'", "\u2019")))

    def test_longest_message_is_scored_quickly(self):
        # The form takes 5,000 characters, and a visitor is waiting.
        for piece in ("we can your ", "https://", "a", "rank ", "\u4f60"):
            text = (piece * 5000)[:5000]
            started = time.monotonic()
            looks_like_spam("Ada", "ada@example.com", text)
            self.assertLess(time.monotonic() - started, 0.5, piece)


class FrequentKindsTests(SimpleTestCase):
    """The three kinds the form gets most, and honest messages close to them."""

    SPAM = [
        "Our platform puts your company at the top of search results almost instantly, with no "
        "waiting. Can I walk you through it?",
        "We can place your brand above competitors within 24 hours. Would you like a sample?",
        "Imagine your business appearing first whenever customers search. We launch it within a day.",
        "When people look for what you offer, your brand should show up first. We make that happen "
        "within a day.",
        "We put you directly in front of people already searching for what you sell. You select the "
        "keywords.",
        "Let me show how you can get guaranteed clicks to your website without SEO and without Pay "
        "Per Click, in less than 48 hours.",
        "We can increase targeted visitor's to your website so it is on Google's first page. Send "
        "your WhatsApp number.",
        "QwRtbXzLpKvNmTyHs",
        "ABCDqwzRTYPLKMNbv",
        'Saw "seperate" on your site; could be a typo. You might check with spellbeacon.example.',
    ]
    HONEST = [
        "I found your site at the top of Google search results for agent evals. We build tools like "
        "that. Would you be interested in a chat?",
        "Our business never shows up in search results. Can you help us get to the top of Google? "
        "We launch in 24 hours.",
        "We are searching for what you offer: an AI engineer. Can I show you how our team works?",
        "You put BM25 above dense retrieval in your search results. We get the opposite with "
        "keywords. Why?",
        "I work on search at a bank. We put our own results above competitors in internal search "
        "pages, using keywords. How would you evaluate that?",
        "I'm planning to join your university for an MSc and would love to hear about funding.",
        "There is a typo on your site: teh. My spell checker found it.",
        "Building agent for banking",
        "Do you have any use for a freelance writer? I have a decade of experience.",
        "AghoghomenaAkasukpe",
        "Congratulations",
        "INTERNATIONALIZATION",
    ]

    def test_frequent_kinds_are_spam(self):
        for message in self.SPAM:
            with self.subTest(message=message[:40]):
                self.assertTrue(looks_like_spam("Ada", "ada@example.com", message))

    def test_honest_messages_close_to_them_are_not(self):
        for message in self.HONEST:
            with self.subTest(message=message[:40]):
                self.assertFalse(looks_like_spam("Ada", "ada@example.com", message))


class FormScoringTests(TestCase):
    def setUp(self):
        cache.clear()

    def send(self, row):
        name, email, message = row
        with mock.patch.dict("os.environ", {"PERSONAL_EMAIL": "owner@example.com"}):
            response = self.client.post(
                reverse("contact:create"), {"name": name, "email": email, "message": message})
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def test_spam_is_kept_and_reported_but_gets_no_reply(self):
        body = self.send(SPAM[0])
        self.assertTrue(Contact.objects.get().is_spam)
        self.assertEqual([m.to for m in mail.outbox], [["owner@example.com"]])
        # The sender is not told, so there is nothing to tune a pitch against.
        self.assertEqual(body, {"success": True, "response": "Message created"})

    def test_a_real_message_still_gets_its_reply(self):
        self.send(REAL[0])
        self.assertFalse(Contact.objects.get().is_spam)
        self.assertEqual([m.to for m in mail.outbox], [[REAL[0][1]], ["owner@example.com"]])

    def test_a_visitor_cannot_choose_the_box(self):
        name, email, message = REAL[0]
        self.client.post(reverse("contact:create"), {
            "name": name, "email": email, "message": message, "is_spam": True,
            "deleted_at": "2026-01-01T00:00:00Z"})
        contact = Contact.objects.get()
        self.assertFalse(contact.is_spam)
        self.assertIsNone(contact.deleted_at)


class ScoreStoredMessagesTests(TestCase):
    """The data migration, run against rows from before scoring existed."""

    migration = importlib.import_module("contact.migrations.0004_score_stored_messages")

    def test_scores_stored_messages_and_changes_nothing_else(self):
        rows = Contact.objects.bulk_create(
            [Contact(name=n, email=e, message=m) for n, e, m in (REAL[0], SPAM[0], SPAM[1])])
        self.migration.score_stored(apps, None)
        self.assertEqual(
            [Contact.objects.get(pk=row.pk).is_spam for row in rows], [False, True, True])
        stored = Contact.objects.get(pk=rows[1].pk)
        self.assertEqual((stored.name, stored.email, stored.message), SPAM[0])
        self.assertIsNone(stored.read_at)
        self.assertEqual(mail.outbox, [])

    def test_no_messages(self):
        self.migration.score_stored(apps, None)
        self.assertFalse(Contact.objects.exists())
