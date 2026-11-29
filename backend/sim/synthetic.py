"""Synthetic patient identities for Indore, Dewas and Ujjain.

Everything generated here is fictional. Names are random combinations of
common given names and surnames; house numbers are random; ABHA numbers follow
the 14-digit ``NN-NNNN-NNNN-NNNN`` shape but are random and flagged synthetic.
No phone numbers are generated, so we never produce a number that could belong
to a real person.
"""

import random
from dataclasses import dataclass
from datetime import date, timedelta

MALE_NAMES = (
    "Aarav", "Abhishek", "Ajay", "Akash", "Aman", "Amit", "Anil", "Ankit", "Arjun",
    "Arvind", "Ashok", "Ayush", "Deepak", "Dinesh", "Dilip", "Ganesh", "Gopal",
    "Harish", "Hemant", "Jagdish", "Kailash", "Kamal", "Karan", "Kishore", "Krishna",
    "Lakhan", "Mahesh", "Manish", "Manoj", "Mohan", "Mukesh", "Naresh", "Nitin",
    "Om Prakash", "Pankaj", "Pradeep", "Prakash", "Pramod", "Rahul", "Rajesh",
    "Rajendra", "Rakesh", "Ramesh", "Ravi", "Rohit", "Sachin", "Sanjay", "Santosh",
    "Shivam", "Shubham", "Sunil", "Suresh", "Vikas", "Vinod", "Vishal", "Yash",
    "Mohammad Arif", "Imran", "Salim", "Javed", "Rizwan", "Faizan", "Irfan",
    "Gurpreet", "Harpreet", "Sandeep", "Bharat", "Bhupendra", "Devendra", "Jitendra",
    "Narendra", "Shailendra", "Tarun", "Vivek", "Ramprasad", "Bhagwan Das",
)
FEMALE_NAMES = (
    "Aarti", "Anita", "Anjali", "Ankita", "Archana", "Asha", "Bhavna", "Deepika",
    "Durga", "Geeta", "Gayatri", "Hema", "Jyoti", "Kalpana", "Kamla", "Kavita",
    "Kiran", "Komal", "Lakshmi", "Laxmi", "Mamta", "Manju", "Meena", "Neha",
    "Nisha", "Pooja", "Poonam", "Prachi", "Pratibha", "Priya", "Radha", "Rajni",
    "Rekha", "Renu", "Ritu", "Rukmini", "Sangeeta", "Sarita", "Savita", "Seema",
    "Shanti", "Shobha", "Shweta", "Sita", "Sunita", "Sushila", "Swati", "Tanvi",
    "Usha", "Vandana", "Vimla", "Yogita", "Farzana", "Nazia", "Rubina", "Shabana",
    "Shaheen", "Ayesha", "Simran", "Manpreet", "Ishita", "Muskan", "Khushi",
)
CHILD_MALE = ("Aarav", "Vihaan", "Reyansh", "Ayaan", "Kabir", "Atharv", "Advik",
              "Arnav", "Krish", "Rudra", "Aryan", "Dev", "Zaid", "Ishaan", "Om")
CHILD_FEMALE = ("Anaya", "Aadhya", "Saanvi", "Pari", "Myra", "Kiara", "Navya",
                "Avni", "Ira", "Inaya", "Zoya", "Riya", "Siya", "Pihu", "Tanu")

SURNAMES = (
    "Sharma", "Verma", "Yadav", "Patel", "Malviya", "Chouhan", "Rathore", "Joshi",
    "Tiwari", "Dubey", "Mishra", "Pandey", "Gupta", "Jain", "Agrawal", "Khan",
    "Qureshi", "Ansari", "Sheikh", "Mansuri", "Patidar", "Solanki", "Parmar",
    "Panwar", "Thakur", "Mandloi", "Choudhary", "Raghuvanshi", "Kushwaha", "Sahu",
    "Soni", "Prajapati", "Meena", "Ahirwar", "Jatav", "Marathe", "Deshpande",
    "Kulkarni", "Sisodia", "Tomar", "Dangi", "Gehlot", "Nagar", "Pathak", "Shukla",
    "Vyas", "Upadhyay", "Trivedi", "Dixit", "Saxena", "Shrivastava", "Khandelwal",
    "Maheshwari", "Bansal", "Goyal", "Lalwani", "Motwani", "Chhabra", "Singh",
    "Kaur", "Bhuriya", "Damor", "Baghel", "Rajput", "Sen", "Kanojia", "Mehra",
)

# (locality, pincode) per city. Pincodes are area-level, not addresses.
LOCALITIES: dict[str, tuple[tuple[str, str], ...]] = {
    "Indore": (
        ("Vijay Nagar", "452010"), ("Palasia", "452001"), ("Rajwada", "452002"),
        ("Sudama Nagar", "452009"), ("Bhawarkuan", "452001"), ("Khajrana", "452016"),
        ("Bengali Square", "452016"), ("Annapurna Road", "452009"),
        ("Musakhedi", "452001"), ("Banganga", "452015"), ("Malharganj", "452002"),
        ("Juni Indore", "452004"), ("Navlakha", "452001"), ("Scheme No. 54", "452010"),
        ("Scheme No. 78", "452010"), ("Nipania", "452010"), ("Sukhliya", "452010"),
        ("Pardeshipura", "452003"), ("Chandan Nagar", "452005"),
        ("Aerodrome Road", "452005"), ("Rajendra Nagar", "452012"),
        ("Rau", "453331"), ("Mhow", "453441"), ("Sanwer", "453551"),
        ("Depalpur", "453115"), ("Betma", "453001"), ("Hatod", "453111"),
    ),
    "Dewas": (
        ("Station Road", "455001"), ("Civil Lines", "455001"), ("Motibungla", "455001"),
        ("Radaganj", "455001"), ("Mishrilal Nagar", "455001"), ("Tekri Road", "455001"),
        ("Industrial Area", "455001"), ("Sonkatch", "455118"), ("Bagli", "455227"),
        ("Kannod", "455332"),
    ),
    "Ujjain": (
        ("Freeganj", "456010"), ("Nanakheda", "456010"), ("Dewas Gate", "456001"),
        ("Madhav Nagar", "456010"), ("Rishi Nagar", "456010"), ("Tower Chowk", "456010"),
        ("Nagjhiri", "456010"), ("Indira Nagar", "456010"), ("Tarana", "456665"),
        ("Badnagar", "456771"), ("Mahidpur", "456443"), ("Ghatiya", "456664"),
    ),
}
CITY_WEIGHTS = (("Indore", 0.72), ("Dewas", 0.14), ("Ujjain", 0.14))


@dataclass(frozen=True)
class SyntheticPerson:
    full_name: str
    sex: str
    age_years: int
    date_of_birth: str
    address: str
    city: str
    abha_id: str | None


class PersonFactory:
    """Generate synthetic people from a dedicated RNG stream."""

    def __init__(
        self,
        rng: random.Random,
        *,
        abha_rate: float,
        abha_rng: random.Random | None = None,
    ) -> None:
        self.rng = rng
        # ABHA digits come from a per-run stream: the patient stream stays
        # identical across policies, while IDs stay unique across runs.
        self.abha_rng = abha_rng or random.Random()
        self.abha_rate = abha_rate
        self._abha_seen: set[str] = set()

    def person(
        self,
        *,
        on_date: date,
        sex: str | None = None,
        age_range: tuple[int, int] | None = None,
    ) -> SyntheticPerson:
        rng = self.rng
        sex = sex or ("female" if rng.random() < 0.49 else "male")
        age = rng.randint(*age_range) if age_range else self._adult_skewed_age()
        if age < 14:
            given = rng.choice(CHILD_FEMALE if sex == "female" else CHILD_MALE)
        else:
            given = rng.choice(FEMALE_NAMES if sex == "female" else MALE_NAMES)
        surname = rng.choice(SURNAMES)
        if surname == "Kaur" and sex == "male":
            surname = "Singh"
        dob = on_date - timedelta(days=age * 365 + rng.randint(0, 364))
        city = self._weighted_city()
        locality, pin = rng.choice(LOCALITIES[city])
        address = (
            f"H.No. {rng.randint(1, 480)}, Gali No. {rng.randint(1, 18)}, "
            f"{locality}, {city}, Madhya Pradesh {pin}"
        )
        return SyntheticPerson(
            full_name=f"{given} {surname}",
            sex=sex,
            age_years=age,
            date_of_birth=dob.isoformat(),
            address=address,
            city=city,
            abha_id=self._abha() if rng.random() < self.abha_rate else None,
        )

    def staff_name(self) -> str:
        sex = "female" if self.rng.random() < 0.55 else "male"
        given = self.rng.choice(FEMALE_NAMES if sex == "female" else MALE_NAMES)
        return f"{given} {self.rng.choice(SURNAMES)}"

    def _adult_skewed_age(self) -> int:
        r = self.rng.random()
        if r < 0.14:
            return self.rng.randint(0, 13)
        if r < 0.22:
            return self.rng.randint(14, 19)
        if r < 0.72:
            return self.rng.randint(20, 49)
        if r < 0.93:
            return self.rng.randint(50, 69)
        return self.rng.randint(70, 92)

    def _weighted_city(self) -> str:
        r = self.rng.random()
        acc = 0.0
        for city, weight in CITY_WEIGHTS:
            acc += weight
            if r < acc:
                return city
        return CITY_WEIGHTS[-1][0]

    def _abha(self) -> str:
        while True:
            rng = self.abha_rng
            digits = f"{rng.randint(10, 99)}{rng.randrange(10**12):012d}"
            abha = f"{digits[:2]}-{digits[2:6]}-{digits[6:10]}-{digits[10:]}"
            if abha not in self._abha_seen:
                self._abha_seen.add(abha)
                return abha
