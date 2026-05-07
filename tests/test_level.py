from tools.level import derive_level


class TestTitleFirst:
    def test_intern(self):
        assert derive_level("Software Engineer Intern", "") == "intern"
        assert derive_level("Summer Analyst", "") == "intern"

    def test_new_grad(self):
        assert derive_level("Graduate Software Engineer", "") == "new-grad"
        assert derive_level("New Grad Engineer", "") == "new-grad"
        assert derive_level("I&T Graduate Programme", "") == "new-grad"

    def test_senior_skip(self):
        assert derive_level("Senior Software Engineer", "") == "senior-skip"
        assert derive_level("Engineering Manager", "") == "senior-skip"
        assert derive_level("VP, Technology", "") == "senior-skip"

    def test_one_to_two(self):
        assert derive_level("Junior Software Engineer", "") == "1-2yr"


class TestJdFallback:
    def test_intern_in_jd(self):
        assert derive_level("Software Engineer", "Internship position. Summer 2026.") == "intern"

    def test_new_grad_in_jd(self):
        assert derive_level("Software Engineer", "Fresh graduates welcome.") == "new-grad"

    def test_yoe_indicates_senior(self):
        assert derive_level("Software Engineer", "5+ years of experience required.") == "senior-skip"

    def test_unknown(self):
        assert derive_level("Software Engineer", "Join our team.") == "unknown"

    def test_one_to_two_in_jd(self):
        assert derive_level("Software Engineer", "1-2 years of experience preferred.") == "1-2yr"
